"""The LiveKit agent worker: joins call rooms and runs the platform's agent runtime.

Run:  uv run python -m voice_platform.voice.livekit_worker dev

Division of labour (checked against docs.livekit.io and the livekit/agents examples,
livekit-agents 1.9, 2026-11-26):
- LiveKit's AgentSession owns audio: VAD (Silero), speech-to-text, text-to-speech,
  turn-taking and interruptions.
- Our CallSession owns the conversation: prompts, call state, the Tool Gateway, limits,
  escalation. The bridge is `llm_node`: LiveKit calls it with the finished user turn and
  speaks whatever it yields. A placeholder LLM object is passed only to enable the
  pipeline's reply step (the pattern used in livekit/agents' llamaindex example).
- Preemptive generation is OFF: replies may run tools with side effects, so a reply must
  only be produced for a turn the caller has actually finished.
- Explicit dispatch only (agent_name). Job metadata carries ids; the call and its pinned
  agent version are loaded from the database inside the organization's context.
LiveKit types stay in this module.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import time
import uuid
from collections.abc import AsyncIterable, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from livekit import rtc
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    APIConnectOptions,
    CloseReason,
    FlushSentinel,
    JobContext,
    JobProcess,
    ModelSettings,
    TurnHandlingOptions,
    cli,
    llm,
    stt,
)
from livekit.agents.utils.hw import get_cpu_monitor
from livekit.agents.voice.agent_session import SessionConnectOptions
from livekit.agents.voice.room_io import AudioInputOptions, RoomOptions
from livekit.plugins import silero

from voice_platform.calls.recorder import CallRecorder
from voice_platform.calls.service import (
    CallSetupError,
    LoadedCall,
    create_inbound_call,
    is_inbound_dispatch,
    load_call,
)
from voice_platform.connections.service import (
    NotConnectedError,
    Services,
    TroubleLog,
    load_services,
)
from voice_platform.infrastructure import models_registry  # noqa: F401  (all tables known to the ORM)
from voice_platform.infrastructure.database import create_engine, create_sessionmaker, is_outage
from voice_platform.integrations.resolve import (
    active_integrations,
    custom_tools,
    mcp_tools_for,
    scheduling_for,
)
from voice_platform.integrations.service import messaging_for
from voice_platform.knowledge.retrieval import CallKnowledge, KnowledgeRetriever
from voice_platform.providers.embeddings.factory import build_embedding_provider, min_similarity
from voice_platform.providers.llm.factory import build_llm_provider, preload_llm_provider
from voice_platform.providers.telephony.livekit_provider import LiveKitProvider
from voice_platform.runtime.llm import LLMRequest, Usage
from voice_platform.runtime.outcome import call_outcome
from voice_platform.runtime.session import CallSession, SessionIdentity, TurnAction, TurnResult
from voice_platform.shared.config import Settings, get_settings
from voice_platform.shared.crypto import SecretBox
from voice_platform.shared.logging import configure_logging, get_logger
from voice_platform.telephony.ports import CallNotAnswered
from voice_platform.tools.catalog import PLATFORM_TOOLS
from voice_platform.tools.gateway import ToolGateway
from voice_platform.tools.registry import ToolRegistry
from voice_platform.usage.costing import CallCost, PriceBook, call_usage, transport_provider
from voice_platform.usage.limits import Limits
from voice_platform.usage.spending import book_for, llm_lines
from voice_platform.voice.background import BackgroundGate
from voice_platform.voice.clips import CLIP_TEXT, Clip, clip_audio
from voice_platform.voice.listening import (
    SPOKEN_CHARS_PER_SECOND,
    TurnEnd,
    answers_early,
    is_echo,
    means_go_on,
)
from voice_platform.voice.speech_stack import (
    build_stt,
    build_tts,
    stt_identity,
    tts_identity,
)
from voice_platform.voice.transcript_filter import is_noise

log = get_logger(__name__)
_background: set[asyncio.Future[None]] = set()  # keeps fire-and-forget tasks referenced

# How long a caller may wait, in seconds.
SETUP_LIMIT = 8.0  # for the database, before an apology
HOLD_ON_AFTER = 5.0  # for a reply, before "one moment, please"
SAVE_LIMIT = 30.0  # after the call: to save what the database hasn't taken yet
SHUTDOWN_LIMIT = 60.0  # for a call's process to finish; must be longer than SAVE_LIMIT
HOLD_ON = "One moment, please."
SAY_AGAIN = "Sorry, I didn't catch that. Could you say it again?"
# Speech services: one quick retry. The worker decides what to do after that (SpeechFaults),
# so LiveKit's own "close the call after N errors" is set out of the way.
_SPEECH_RETRY = APIConnectOptions(max_retry=1, retry_interval=0.5, timeout=8.0)
SPEECH_OPTIONS = SessionConnectOptions(
    stt_conn_options=_SPEECH_RETRY, tts_conn_options=_SPEECH_RETRY, max_unrecoverable_errors=20
)


class _RuntimeDrivenLLM(llm.LLM):  # type: ignore[type-arg]
    """Never called: PlatformAgent.llm_node produces every reply. LiveKit only needs an LLM
    object present to run the reply step of the voice pipeline."""

    def chat(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("replies come from PlatformAgent.llm_node")


class PlatformAgent(Agent):
    def __init__(self, runtime: CallSession, recorder: CallRecorder) -> None:
        super().__init__(instructions="")  # instructions live in the platform's prompt layers
        self._runtime = runtime
        self._recorder = recorder
        self._lock = asyncio.Lock()
        self._heard: set[str] = set()  # caller messages the runtime has already handled
        self.pending_action: TurnResult | None = None
        self.last_reply = ""  # to repeat if the caller couldn't hear it
        self.speaking_since: float | None = None
        self.sound_began: float | None = None
        self.seconds_spoken = 0.0  # in this call, without pauses
        self.owed_notice = ""  # what the caller has to be told, but cut off: said next
        self.ignore_next_words = False  # they came from the room, not the caller
        self.last_sound = 0.0  # when the agent last finished speaking
        self.on_echo: Callable[[], None] = lambda: None

    def _unheard(self, chat_ctx: llm.ChatContext) -> list[llm.ChatMessage]:
        return [
            item
            for item in chat_ctx.items
            if isinstance(item, llm.ChatMessage)
            and item.role == "user"
            and item.id not in self._heard
            and (item.text_content or "").strip()
        ]

    def has_unheard(self) -> bool:
        return bool(self._unheard(self.chat_ctx))

    async def llm_node(
        self,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool],
        model_settings: ModelSettings,
    ) -> AsyncIterable[str | FlushSentinel]:
        del tools, model_settings
        # Everything the caller said that the runtime hasn't handled yet, in order. A caller
        # who pauses mid-sentence ("a table for Sunday... at 8") produces two turns; if the
        # second one interrupts the first before it was handled, both parts are used.
        unheard = self._unheard(chat_ctx)
        if not unheard:
            return
        # Shielded: once started, a turn always finishes (a booking or message is never left
        # half-done because the caller spoke again). Only the spoken reply is dropped.
        turn = asyncio.ensure_future(self._handle(unheard))
        await asyncio.wait({turn}, timeout=HOLD_ON_AFTER)
        if not turn.done():
            yield HOLD_ON
            yield FlushSentinel()  # speak it now, not together with the reply
        result = await asyncio.shield(turn)
        if result is not None and result.say:
            self.last_reply = result.say
            yield result.say

    def _not_meant_for_us(self, text: str) -> str | None:
        """Why these words should be ignored, as if nothing was said. None: they count."""
        if is_noise(text):
            return "noise"
        if self.ignore_next_words:
            return "background"
        speech = self.session.current_speech
        speaking = (
            speech is not None
            and not speech.done()
            and not speech.interrupted
            and self.speaking_since is not None
        )
        just_spoke = time.monotonic() - self.last_sound < ECHO_SECONDS
        if (speaking or just_spoke) and is_echo(text, self.last_reply, overlapping=speaking):
            self.on_echo()
            return "echo"
        if not speaking or self.speaking_since is None:
            return None
        if answers_early(self.last_reply, time.monotonic() - self.speaking_since):
            return None
        min_words = self._runtime.config.advanced.min_interruption_words
        return "go_on" if means_go_on(text, min_words) else None

    async def stt_node(
        self, audio: AsyncIterable[rtc.AudioFrame], model_settings: ModelSettings
    ) -> AsyncIterable[stt.SpeechEvent]:
        """The provider's transcripts, minus the ones that aren't the caller saying something
        to the agent: noise (subtitle phrases a model "hears" on the line), people in the
        room, an echo, or "uh-huh" while the agent talks. After those the agent carries on."""
        async for event in Agent.default.stt_node(self, audio, model_settings):
            if (
                event.type
                in (stt.SpeechEventType.FINAL_TRANSCRIPT, stt.SpeechEventType.INTERIM_TRANSCRIPT)
                and event.alternatives
                and (why := self._not_meant_for_us(event.alternatives[0].text))
            ):
                if event.type is stt.SpeechEventType.FINAL_TRANSCRIPT:
                    self.ignore_next_words = False
                    log.info("worker.transcript_ignored", why=why)
                continue
            yield event

    async def _handle(self, items: list[llm.ChatMessage]) -> TurnResult | None:
        async with self._lock:  # one turn at a time, in order
            items = [i for i in items if i.id not in self._heard]  # handled while waiting
            if not items:
                return None
            caller_text = " ".join((i.text_content or "").strip() for i in items)
            self._heard.update(i.id for i in items)
            result = await self._runtime.handle_user_turn(caller_text)
            if self.owed_notice and result.say:
                result = dataclasses.replace(result, say=f"{self.owed_notice} {result.say}")
                self.owed_notice = ""
            self._recorder.record_turn(
                caller_text,
                result,
                turns=self._runtime.state.turns,
                intent=self._runtime.state.intent,
            )
            if result.action is not TurnAction.CONTINUE:
                self.pending_action = result
            return result


def prewarm(proc: JobProcess) -> None:
    settings = _settings()
    proc.userdata["vad"] = silero.VAD.load(
        activation_threshold=settings.vad_activation_threshold,
        min_speech_duration=settings.vad_min_speech_seconds,
        min_silence_duration=settings.vad_min_silence_seconds,
    )
    preload_llm_provider(settings)


FULL = 0.7  # LiveKit's own limit in production: at this load a worker takes no new calls
CALLS_PER_CORE = 4  # LiveKit suggests 4 cores for 10 to 25 calls


def worker_load(processor: float, calls: int, max_calls: int) -> float:
    """How busy a worker is: by its processor or its number of calls, whichever is nearer
    the limit."""
    return max(processor, FULL * calls / max_calls)


class PlatformServer(AgentServer):
    """Counts calls it has accepted but not started yet exactly. LiveKit estimates them, and
    for an idle worker the estimate is so high that when several people ring in the same
    moment some are never answered (seen in scripts/load_test.py with RING_WITHIN=0)."""

    max_calls = 0  # 0 = CALLS_PER_CORE

    def _get_effective_load(self) -> float:
        most = self.max_calls or max(1, round(CALLS_PER_CORE * get_cpu_monitor().cpu_count()))
        return worker_load(self._worker_load, len(self.active_jobs) + self._reserved_slots, most)


# Processes kept warm so a call doesn't wait ~4 s for one to start (WORKER_IDLE_PROCESSES).
server = PlatformServer(num_idle_processes=1)
server.setup_fnc = prewarm


def _settings() -> Settings:
    s = get_settings()
    configure_logging(s.log_level, s.log_json)
    return s


# LiveKit's per-turn measurements, in seconds, under the names the call inspector shows.
_CALLER_TIMING = {"transcription_delay": "stt_ms", "end_of_turn_delay": "end_of_turn_ms"}
_AGENT_TIMING = {
    "llm_node_ttft": "llm_first_token_ms",
    "tts_node_ttfb": "tts_first_audio_ms",
    "e2e_latency": "response_ms",
}


def turn_timing(role: str, metrics: dict[str, float]) -> dict[str, Any]:
    """Milliseconds for one turn ({} when LiveKit measured nothing we show)."""
    names = _CALLER_TIMING if role == "user" else _AGENT_TIMING if role == "assistant" else {}
    out: dict[str, Any] = {
        ours: round(metrics[theirs] * 1000) for theirs, ours in names.items() if theirs in metrics
    }
    if out:
        out["speaker"] = "caller" if role == "user" else "agent"
    return out


def speech_used(model_usage: list[Any]) -> tuple[float, int]:
    """(seconds of caller audio transcribed, characters spoken) from LiveKit's usage summary."""
    seconds = sum(
        float(getattr(u, "audio_duration", 0) or 0)
        for u in model_usage
        if getattr(u, "type", "") == "stt_usage"
    )
    chars = sum(
        int(getattr(u, "characters_count", 0) or 0)
        for u in model_usage
        if getattr(u, "type", "") == "tts_usage"
    )
    return seconds, chars


def call_cost(
    settings: Settings,
    book: PriceBook,
    services: Services = Services(),  # noqa: B008  (frozen)
    *,
    channel: str,
    duration_seconds: float,
    model_usage: list[Any],
    usage_by_tier: dict[str, Usage],
    at: datetime,
) -> CallCost:
    """What the call used, priced from the book in effect at `at`."""
    stt_seconds, tts_chars = speech_used(model_usage)
    lines = call_usage(
        duration_seconds=duration_seconds,
        channel=channel,
        transport=transport_provider(settings.livekit_url),
        stt=(*stt_identity(settings, services.listen), stt_seconds),
        tts=(*tts_identity(services.speak), tts_chars),
        llm=llm_lines(settings, services.think, usage_by_tier),
    )
    return book.price(lines, at)


def greeting_parts(text: str, must_hear: str) -> tuple[str, str]:
    """(what the caller can't talk over, the rest). Only a recording notice has to be heard
    in full, because the recording is already running."""
    if not must_hear:
        return "", text
    at = text.find(must_hear)
    if at < 0:  # reworded for speech: keep all of it
        return text, ""
    end = at + len(must_hear)
    return text[:end].strip(), text[end:].strip()


def was_heard(notice: str, text: str, seconds: float) -> bool:
    """Had the agent got past `notice` when it was cut off after `seconds` of `text`?"""
    at = text.find(notice)
    # A little generous: saying it twice to someone who heard it sounds broken.
    return at < 0 or seconds * SPOKEN_CHARS_PER_SECOND * 1.2 >= at + len(notice)


RESUME_AFTER = 3.0  # seconds, until this call has shown how fast speech-to-text is


def resume_after(delays: list[float]) -> float:
    """How long a sentence stays paused after a sound, waiting to learn whether it was words.
    Shorter than speech-to-text needs, and the agent talks on over a caller who did cut in.
    `delays`: seconds from the caller's last sound to the transcript, latest last."""
    if not delays:
        return RESUME_AFTER
    return min(max(1.5 * max(delays[-5:]), 1.5), 6.0)


async def _warm(warm_up: Any, request: LLMRequest) -> None:
    try:
        await warm_up(request)
    except Exception as exc:  # warming is best-effort; the call goes on without it
        log.warning("worker.warm_up_failed", error=type(exc).__name__)


_TRANSFER_FAILED_MESSAGE = (
    "I'm sorry, I couldn't reach anyone right now. I can take a message so they can call you back."
)
CALLEE_IDENTITY = "callee"
SILENCE_SECONDS = 10.0
ECHO_SECONDS = 10.0  # the transcript of a long echo can arrive this long after the last word
MAX_FALSE_STOPS = 2  # pauses for a sound that turned out to be nothing


def _sip_participant(ctx: JobContext) -> rtc.RemoteParticipant | None:
    return next(
        (
            p
            for p in ctx.room.remote_participants.values()
            if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP
        ),
        None,
    )


def recording_key(loaded: LoadedCall) -> str:
    # Ids only: no names or numbers in file paths.
    return f"{loaded.organization_id.hex}/{loaded.call_id.hex}.ogg"


def _knowledge_service(
    settings: Settings, services: Services, sm: Any, loaded: LoadedCall
) -> dict[str, Any]:
    """Knowledge lookups for this call, if the agent version uses any knowledge bases."""
    kb_ids = []
    for raw in loaded.config.knowledge_base_ids:
        try:
            kb_ids.append(uuid.UUID(raw))
        except ValueError:
            continue
    if not kb_ids:
        return {}
    retriever = KnowledgeRetriever(
        sm,
        build_embedding_provider(settings, services.search),
        min_similarity=min_similarity(settings, services.search),
    )
    return {"knowledge": CallKnowledge(retriever, loaded.organization_id, kb_ids)}


class SpeechFaults:
    """Counts speech failures in a row and says what to do about the latest one.

    A single failure may be a blip: ask the caller again, or repeat what they couldn't hear.
    A second one in a row means the service is down: hand over or say goodbye."""

    def __init__(self) -> None:
        self._stt = 0
        self._tts = 0
        self.pending: str | None = None  # "stt" | "tts", not dealt with yet

    def failed(self, error_type: str) -> None:
        if error_type == "stt_error":
            self._stt += 1
            self.pending = "stt"
        elif error_type == "tts_error":
            self._tts += 1
            self.pending = "tts"

    def heard(self) -> None:
        self._stt = 0

    def spoke(self) -> None:
        self._tts = 0

    def take(self) -> tuple[str, bool] | None:
        """(service, down for good) for the pending failure, once."""
        if self.pending is None:
            return None
        service, self.pending = self.pending, None
        return service, (self._stt if service == "stt" else self._tts) >= 2


def unexpected_end(reason: CloseReason | None, *, link_lost: bool = False) -> str | None:
    """Why a conversation the worker didn't end was cut off; None if the caller hung up."""
    if reason is CloseReason.ERROR:
        return "speech_unavailable"
    if link_lost or reason is CloseReason.JOB_SHUTDOWN:  # the media server dropped the call
        return "connection_lost"
    return None


async def _play(session: AgentSession[Any], clip: Clip) -> None:
    handle = session.say(
        CLIP_TEXT[clip],
        audio=clip_audio(clip),
        allow_interruptions=False,
        add_to_chat_ctx=False,
    )
    await handle.wait_for_playout()


async def _hang_up(ctx: JobContext) -> None:
    """The agent leaving doesn't end the call: the caller would stay on a silent line."""
    try:
        await asyncio.wait_for(LiveKitProvider(_settings()).hang_up(ctx.room.name), timeout=5)
    except Exception as exc:
        log.error("worker.hang_up_failed", room=ctx.room.name, error=type(exc).__name__)


async def _apologise(ctx: JobContext, clip: Clip) -> None:
    """Answered, but there is no agent to talk to: say so instead of dead air, and hang up.
    Uses a recorded sentence, so it works whatever else is down."""
    try:
        session: AgentSession[Any] = AgentSession()
        await session.start(room=ctx.room, agent=Agent(instructions=""))
        await asyncio.wait_for(_play(session, clip), timeout=20)
        await session.aclose()
    except Exception as exc:  # the caller may have hung up already
        log.warning("worker.apology_failed", error=type(exc).__name__)
    await _hang_up(ctx)


async def _while_database_returns[T](load: Callable[[], Awaitable[T]]) -> T:
    """Ride out a short database interruption at the start of a call."""
    async with asyncio.timeout(SETUP_LIMIT):
        while True:
            try:
                return await load()
            except Exception as exc:
                if not is_outage(exc):
                    raise
                log.warning("worker.database_unavailable", error=type(exc).__name__)
            await asyncio.sleep(0.5)


async def _answer_phone_call(
    ctx: JobContext, sm: Any, metadata: dict[str, Any], defaults: Limits
) -> LoadedCall:
    """A phone call to a business number: wait for the caller (the SIP participant), then
    create the call record for whichever agent the number is assigned to right now."""
    t0 = time.perf_counter()
    await ctx.connect()
    t_connect = time.perf_counter()
    caller = await ctx.wait_for_participant(kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP)
    log.info(
        "worker.phone_caller_joined",
        connect_s=round(t_connect - t0, 2),
        wait_s=round(time.perf_counter() - t_connect, 2),
    )
    attrs = caller.attributes
    return await _while_database_returns(
        lambda: create_inbound_call(
            sm,
            metadata,
            room_name=ctx.room.name,
            from_number=attrs.get("sip.phoneNumber"),
            to_number=attrs.get("sip.trunkPhoneNumber"),
            defaults=defaults,
        )
    )


@server.rtc_session(agent_name=get_settings().livekit_agent_name)
async def entrypoint(ctx: JobContext) -> None:
    settings = _settings()
    # One process per call: keep one connection, so many calls don't use up the database's.
    engine = create_engine(settings, pool_size=1, max_overflow=4)
    defaults = Limits.from_settings(settings)
    sm = create_sessionmaker(engine)
    try:
        metadata = json.loads(ctx.job.metadata or "{}")
        if is_inbound_dispatch(metadata):
            loaded = await _answer_phone_call(ctx, sm, metadata, defaults)
        else:
            loaded = await _while_database_returns(lambda: load_call(sm, metadata, defaults))
    except (CallSetupError, json.JSONDecodeError) as exc:
        log.warning("worker.call_rejected", reason=str(exc), room=ctx.room.name)
        if isinstance(exc, CallSetupError) and exc.code in ("no_agent", "not_published"):
            await _apologise(ctx, Clip.NOT_TAKING_CALLS)
        elif isinstance(exc, CallSetupError) and exc.code == "lines_busy":
            await _apologise(ctx, Clip.LINES_BUSY)
        await engine.dispose()
        ctx.shutdown(reason="call not found")
        return
    except Exception as exc:  # most likely the database is down
        log.error("worker.call_not_loaded", room=ctx.room.name, error=type(exc).__name__)
        await _apologise(ctx, Clip.TROUBLE_GOODBYE)
        await engine.dispose()
        ctx.shutdown(reason="call could not be loaded")
        return

    recorder = CallRecorder(sm, loaded.organization_id, loaded.call_id)

    async def give_up(end_reason: str, *, apologise: bool) -> None:
        """The conversation never started."""
        if apologise:
            await _apologise(ctx, Clip.TROUBLE_GOODBYE)
        recorder.end(status="failed", end_reason=end_reason)
        await recorder.close(SAVE_LIMIT)
        await engine.dispose()
        ctx.shutdown(reason=end_reason)

    trouble = TroubleLog(sm)  # with online services, for the operator
    telephony = LiveKitProvider(settings)
    if loaded.direction == "outbound":
        if not loaded.outbound_trunk_id or not loaded.to_number:
            await give_up("outbound_not_set_up", apologise=False)
            return
        await ctx.connect()
        recorder.event("outbound_dialing")
        dial_started = time.perf_counter()
        try:
            await telephony.place_call(
                room=ctx.room.name,
                trunk_id=loaded.outbound_trunk_id,
                to=loaded.to_number,
                participant_identity=CALLEE_IDENTITY,
            )
        except CallNotAnswered as exc:
            log.info("worker.outbound_not_answered", call_id=str(loaded.call_id), reason=exc.reason)
            recorder.event("outbound_not_answered", reason=exc.reason, sip_status=exc.sip_status)
            await give_up(f"not_answered_{exc.reason}", apologise=False)
            return
        except Exception as exc:  # the media server refused or couldn't be reached
            log.error(
                "worker.outbound_failed", call_id=str(loaded.call_id), error=type(exc).__name__
            )
            await give_up("not_answered_failed", apologise=False)
            return
        await ctx.wait_for_participant(identity=CALLEE_IDENTITY)
        recorder.event(
            "outbound_answered", ring_seconds=round(time.perf_counter() - dial_started, 1)
        )
    try:
        services = await _while_database_returns(lambda: load_services(sm, settings, trouble))
        session = _build_session(ctx, settings, services, loaded)
        runtime, llm_provider = await _build_runtime(settings, services, sm, loaded, recorder)
    except NotConnectedError as exc:
        log.error("worker.service_not_connected", job=str(exc), call_id=str(loaded.call_id))
        await give_up("not_set_up", apologise=True)
        return
    except Exception:
        log.exception("worker.setup_failed", call_id=str(loaded.call_id))
        await give_up("setup_failed", apologise=True)
        return
    agent = PlatformAgent(runtime, recorder)
    gate = BackgroundGate()

    end_reason = {"value": "caller_hung_up", "status": "completed"}
    recording: dict[str, str] = {}
    started: dict[str, float] = {}  # monotonic time the call was answered
    listen_delays: list[float] = []  # caller stops speaking -> their words, per turn
    response_ms: list[float] = []  # caller stops speaking -> agent starts, per reply
    faults = SpeechFaults()
    closed = asyncio.Event()
    finished = asyncio.Event()  # the worker itself ended the conversation
    link_lost = asyncio.Event()
    speech_trouble = asyncio.Event()  # a speech failure is being dealt with

    def save_cost() -> None:
        if "at" not in started:
            return
        try:
            cost = call_cost(
                settings,
                book_for(settings, services),
                services,
                channel=loaded.channel,
                duration_seconds=time.monotonic() - started["at"],
                model_usage=list(session.usage.model_usage),
                usage_by_tier=runtime.usage_by_tier,
                at=datetime.now(UTC),
            )
            recorder.save_cost(
                cost,
                agent_id=loaded.agent_id,
                agent_version_id=loaded.agent_version_id,
                avg_response_ms=round(sum(response_ms) / len(response_ms), 1)
                if response_ms
                else None,
                slowest_response_ms=max(response_ms, default=None),
            )
        except Exception as exc:  # costs must never stop the call from being closed
            log.error("worker.cost_failed", call_id=str(loaded.call_id), error=repr(exc))

    async def on_shutdown(*_: Any) -> None:
        # The end is queued first: if time runs out, it is the part that matters most.
        outcome: str | None = call_outcome(
            runtime.state, transferred=end_reason["status"] == "transferred"
        )
        if end_reason["status"] == "failed" and outcome not in ("task_completed", "message_taken"):
            outcome = None  # cut short: not an answered call
        recorder.end(status=end_reason["status"], end_reason=end_reason["value"], outcome=outcome)
        save_cost()
        try:
            if loaded.channel != "phone" or end_reason["status"] != "transferred":
                await _hang_up(ctx)  # after a transfer the line belongs to the carrier
            if recording:
                try:
                    await asyncio.wait_for(telephony.stop_recording(recording["id"]), timeout=5)
                    recorder.recording_stopped()
                except Exception as exc:
                    log.error("worker.recording_stop_failed", error=type(exc).__name__)
            await recorder.close(SAVE_LIMIT)
        finally:
            close = getattr(llm_provider, "aclose", None)
            if close is not None:
                await close()
            await trouble.flush()
            await engine.dispose()

    ctx.add_shutdown_callback(on_shutdown)

    # While our own connection to the media server is down, the caller "leaving" says nothing
    # about them hanging up.
    ctx.room.on("reconnecting", link_lost.set)
    ctx.room.on("reconnected", link_lost.clear)

    # Listeners first: the caller may hang up, or speech may fail, during the greeting.
    @session.on("close")
    def _on_close(ev: Any) -> None:  # caller hung up, the room went away, or speech broke
        if not finished.is_set():
            update = unexpected_end(getattr(ev, "reason", None), link_lost=link_lost.is_set())
            if update is not None:
                end_reason.update(value=update, status="failed")
        closed.set()

    @session.on("error")
    def _on_error(ev: Any) -> None:
        error = ev.error
        if not getattr(error, "recoverable", True):
            faults.failed(getattr(error, "type", ""))
            log.error(
                "worker.speech_error",
                call_id=str(loaded.call_id),
                service=getattr(error, "type", ""),
                error=type(getattr(error, "error", error)).__name__,
            )

    @session.on("user_input_transcribed")
    def _on_transcribed(ev: Any) -> None:
        if ev.is_final:
            faults.heard()

    @session.on("conversation_item_added")
    def _on_item(ev: Any) -> None:
        # Per-turn latency measured by LiveKit (end of speech, transcription, first audio).
        item = ev.item
        metrics = getattr(item, "metrics", None)
        if metrics:
            numbers = {k: v for k, v in dict(metrics).items() if isinstance(v, int | float)}
            role = getattr(item, "role", None)
            log.info(
                "worker.turn_metrics",
                role=role,
                call_id=str(loaded.call_id),
                **{k: round(v, 3) for k, v in numbers.items()},
            )
            if str(role) == "user" and numbers.get("transcription_delay", 0) > 0:
                listen_delays.append(numbers["transcription_delay"])
                session.options.interruption["false_interruption_timeout"] = resume_after(
                    listen_delays
                )
            if "tts_node_ttfb" in numbers:
                faults.spoke()
            timing = turn_timing(str(role), numbers)
            if "response_ms" in timing:
                response_ms.append(float(timing["response_ms"]))
            if timing:  # shown on the call inspector's timeline
                recorder.event("turn_timing", **timing)

    async def _say(text: str, *, can_interrupt: bool = False) -> bool:
        """False if the caller cut it off."""
        agent.last_reply = text
        handle = session.say(
            text,
            allow_interruptions=can_interrupt and loaded.config.advanced.interruptions_enabled,
            add_to_chat_ctx=False,
        )
        await handle
        return not handle.interrupted

    async def _greet() -> None:
        result = runtime.greeting(outbound=loaded.direction == "outbound")
        recorder.record_turn(None, result, turns=runtime.state.turns, intent=runtime.state.intent)
        safety = loaded.config.safety
        notice = safety.recording_notice.strip() if settings.recordings_enabled else ""
        fixed, rest = greeting_parts(result.say, notice)
        if fixed:
            await _say(fixed)
            if agent.has_unheard():  # they asked something meanwhile: answer that instead
                session.generate_reply()
                return
        if not rest:
            return
        if await _say(rest, can_interrupt=True):
            if not loaded.config.advanced.interruptions_enabled and agent.has_unheard():
                session.generate_reply()
            return
        disclosure = safety.ai_disclosure.strip()
        if disclosure and not was_heard(disclosure, result.say, agent.seconds_spoken):
            agent.owed_notice = disclosure

    @session.on("agent_state_changed")
    def _on_agent_state(ev: Any) -> None:
        if ev.new_state == "speaking":
            agent.speaking_since = agent.speaking_since or time.monotonic()
            agent.sound_began = time.monotonic()
            return
        if ev.old_state == "speaking":
            agent.last_sound = time.monotonic()
            if agent.sound_began is not None:
                agent.seconds_spoken += agent.last_sound - agent.sound_began
                agent.sound_began = None
        if session.current_speech is None or session.current_speech.done():
            agent.speaking_since = None

    def _stop_only_for_words() -> None:
        # Pausing at every sound would chop up the agent's sentences on this line.
        session.options.interruption["min_words"] = max(
            2, loaded.config.advanced.min_interruption_words
        )

    agent.on_echo = _stop_only_for_words
    false_stops: list[float] = []

    @session.on("agent_false_interruption")
    def _on_false_stop(_: Any) -> None:
        false_stops.append(time.monotonic())
        if len(false_stops) >= MAX_FALSE_STOPS:
            _stop_only_for_words()

    async def _watch_background() -> None:
        """People talking near the caller look like a caller who never stops."""
        since: float | None = None
        sure = 0  # checks in a row
        while not gate.active and not closed.is_set() and not finished.is_set():
            await asyncio.sleep(0.5)
            if session.user_state != "speaking":
                since = None
                sure = 0
                continue
            since = since or time.monotonic()
            found = time.monotonic() - since > 2 and gate.only_background()
            sure = sure + 1 if found else 0
            if sure >= 2:
                gate.active = True
                agent.ignore_next_words = time.monotonic() - since < 5
                recorder.event("background_voices")
                log.info("worker.background_voices", call_id=str(loaded.call_id))

    async def _speak_runtime(result: TurnResult) -> None:
        recorder.record_turn(None, result, turns=runtime.state.turns, intent=runtime.state.intent)
        if result.say:
            # A goodbye is said to the end; anything else the caller can talk over.
            await _say(result.say, can_interrupt=result.action is TurnAction.CONTINUE)
        if result.action is not TurnAction.CONTINUE:
            agent.pending_action = result

    silence_task: dict[str, asyncio.Future[None]] = {}

    async def _while_silent() -> None:
        # Re-prompt every SILENCE_SECONDS while the caller stays quiet; the runtime decides
        # when to give up (max_silence_reprompts) and returns END_CALL.
        try:
            while session.user_state == "away" and agent.pending_action is None:
                if closed.is_set() or finished.is_set() or speech_trouble.is_set():
                    return
                await _speak_runtime(await runtime.handle_silence())
                await asyncio.sleep(SILENCE_SECONDS)
        except Exception as exc:
            log.error("worker.silence_prompt_failed", error=type(exc).__name__)

    @session.on("user_state_changed")
    def _on_user_state(ev: Any) -> None:
        running = silence_task.get("t")
        if getattr(ev, "new_state", None) == "away" and (running is None or running.done()):
            silence_task["t"] = asyncio.ensure_future(_while_silent())

    async def _transfer(reason: str | None) -> bool:
        """Hand the caller to the business's number. False if that isn't possible."""
        destination = loaded.config.escalation.transfer_number
        caller = _sip_participant(ctx)
        if caller is None or not destination:
            return False
        recorder.event("transfer_started", reason=reason)
        try:
            await telephony.transfer_call(
                room=ctx.room.name, participant_identity=caller.identity, destination=destination
            )
        except Exception as exc:  # no answer, or the media server couldn't do it
            why = exc.reason if isinstance(exc, CallNotAnswered) else "failed"
            log.warning(
                "worker.transfer_failed",
                call_id=str(loaded.call_id),
                reason=why,
                error=type(exc).__name__,
            )
            recorder.event("transfer_failed", reason=why)
            return False
        recorder.event("transferred", reason=reason)
        end_reason.update(value="transferred_to_human", status="transferred")
        return True

    async def _without_speech(service: str) -> None:
        """The agent can't hear or can't speak: a person if there is one, else goodbye."""
        recorder.event("speech_unavailable", service=service)
        end_reason.update(value="speech_unavailable", status="failed")
        can_transfer = (
            loaded.config.escalation.enabled
            and loaded.config.escalation.transfer_number
            and _sip_participant(ctx) is not None
        )
        if can_transfer:
            await _play(session, Clip.TROUBLE_TRANSFER)
            if await _transfer("speech_unavailable"):
                return
        await _play(session, Clip.TROUBLE_GOODBYE)

    async def _speech_fault_ends_call() -> bool:
        """Deal with a speech failure, if there is one. True: the call is over."""
        fault = faults.take()
        if fault is None:
            return False
        speech_trouble.set()  # no "are you still there?" on top of this
        try:
            return await _deal_with(*fault)
        finally:
            speech_trouble.clear()

    def _drop_current_speech() -> None:
        # A sentence whose audio never came can hold up everything after it.
        current = session.current_speech
        if current is not None and not current.done():
            current.interrupt(force=True)

    async def _deal_with(service: str, down: bool) -> bool:
        recorder.event("speech_error", service=service)
        if not down and service == "stt":
            await _say(SAY_AGAIN)
            return False
        if not down:
            # The caller heard nothing. Keep them on the line and say it again.
            _drop_current_speech()
            await _play(session, Clip.ONE_MOMENT)
            again = session.say(agent.last_reply, allow_interruptions=False, add_to_chat_ctx=False)
            while not again.done() and faults.pending != "tts":  # noqa: ASYNC110
                await asyncio.sleep(0.1)
            if faults.pending != "tts":
                faults.spoke()
                return False
            faults.take()
            _drop_current_speech()
        await _without_speech(service)
        return True

    async def _converse() -> None:
        await session.start(
            room=ctx.room,
            agent=agent,
            room_options=RoomOptions(audio_input=AudioInputOptions(noise_cancellation=gate)),
        )
        recorder.mark_started()
        watching = asyncio.ensure_future(_watch_background())
        _background.add(watching)
        watching.add_done_callback(_background.discard)
        started["at"] = time.monotonic()
        if loaded.config.safety.recording_notice.strip() and settings.recordings_enabled:
            # Recorded only when the greeting tells the caller so (the notice is part of it).
            # Started alongside the greeting so it never delays the first words.
            async def _start_recording() -> None:
                key = recording_key(loaded)
                try:
                    recording["id"] = await telephony.start_recording(
                        room=ctx.room.name, storage_key=key
                    )
                    recorder.recording_started(recording["id"], key)
                    recorder.event("recording_started")
                except Exception as exc:  # a recording problem never stops the call
                    log.error("worker.recording_start_failed", error=type(exc).__name__)

            rec_task = asyncio.ensure_future(_start_recording())
            _background.add(rec_task)
            rec_task.add_done_callback(_background.discard)
        await _greet()

        # Act on transfer / end-of-call decisions after the reply has been spoken.
        while not closed.is_set():
            try:
                await asyncio.wait_for(closed.wait(), timeout=0.25)
                return
            except TimeoutError:
                pass
            if await _speech_fault_ends_call():
                return
            if agent.pending_action is None:
                over = runtime.check_time_limit()  # the agent's maximum call length
                if over is not None:
                    await _speak_runtime(over)
            action = agent.pending_action
            if action is None:
                continue
            current = session.current_speech
            if current is not None:
                await current.wait_for_playout()
            if action.action is not TurnAction.TRANSFER:
                end_reason.update(
                    value=action.end_reason, status="failed" if action.failed else "completed"
                )
                return
            reason = action.handoff.reason if action.handoff else None
            if loaded.channel != "phone" or _sip_participant(ctx) is None:
                # Browser test calls end with the handoff logged; there is no line to hand over.
                end_reason.update(value="transferred_to_human", status="transferred")
                log.info("worker.transfer_requested", call_id=str(loaded.call_id), reason=reason)
                return
            if await _transfer(reason):
                return
            agent.pending_action = None
            await _say(_TRANSFER_FAILED_MESSAGE)

    try:
        await _converse()
    except Exception:
        if not closed.is_set():  # otherwise the caller hung up while something was being said
            log.exception("worker.call_failed", call_id=str(loaded.call_id))
            end_reason.update(value="agent_error", status="failed")
            try:
                await asyncio.wait_for(_play(session, Clip.TROUBLE_GOODBYE), timeout=20)
            except Exception as exc:
                log.warning("worker.apology_failed", error=type(exc).__name__)
    finished.set()
    ctx.shutdown(reason=end_reason["value"])


async def _build_runtime(
    settings: Settings, services: Services, sm: Any, loaded: LoadedCall, recorder: CallRecorder
) -> tuple[CallSession, Any]:
    """The conversation for this call, with the tools and systems this business uses."""
    integrations = await _while_database_returns(
        lambda: active_integrations(sm, loaded.organization_id)
    )
    box = SecretBox.from_settings(settings)
    own = custom_tools(box, loaded.organization_id, integrations, {t.name for t in PLATFORM_TOOLS})
    external = await mcp_tools_for(
        box,
        loaded.organization_id,
        integrations,
        {t.name for t in (*PLATFORM_TOOLS, *own)},
    )
    registry = ToolRegistry([*PLATFORM_TOOLS, *own, *external])
    llm_provider = build_llm_provider(settings, services.think)
    runtime = CallSession(
        SessionIdentity(
            loaded.organization_id,
            loaded.agent_id,
            loaded.agent_version_id,
            loaded.agent_name,
            str(loaded.call_id),
        ),
        loaded.config,
        llm_provider,
        registry,
        ToolGateway(registry, recorder),
        services={
            "message_sink": recorder,
            "scheduling": await scheduling_for(
                sm, loaded.organization_id, loaded.config, integrations, app=settings, box=box
            ),
            "messaging": messaging_for(sm, box, loaded.organization_id, integrations),
            **_knowledge_service(settings, services, sm, loaded),
        },
        reply_budget_seconds=settings.llm_reply_budget_seconds,
    )
    warm_up = getattr(llm_provider, "warm_up", None)
    if warm_up is not None:
        # A local model reads its instructions while the greeting plays, not on turn one.
        task = asyncio.ensure_future(_warm(warm_up, runtime.opening_request()))
        _background.add(task)
        task.add_done_callback(_background.discard)
    return runtime, llm_provider


def _build_session(
    ctx: JobContext, settings: Settings, services: Services, loaded: LoadedCall
) -> AgentSession[Any]:
    adv = loaded.config.advanced
    return AgentSession(
        stt=build_stt(settings, loaded.config, services.listen),
        tts=build_tts(settings, loaded.config, services.speak),
        vad=ctx.proc.userdata["vad"],
        llm=_RuntimeDrivenLLM(),
        turn_handling=TurnHandlingOptions(
            turn_detection=TurnEnd(),
            endpointing={
                "mode": "fixed",
                "min_delay": adv.endpointing_min_delay_ms / 1000,
                "max_delay": adv.endpointing_max_delay_ms / 1000,
            },
            interruption={
                "enabled": adv.interruptions_enabled,
                # Adaptive (model-based) interruption is a LiveKit Cloud feature; locally use VAD.
                "mode": "vad",
                # Pause as soon as the caller speaks. PlatformAgent.stt_node then decides from
                # the words whether to stop (min_interruption_words) or carry on.
                "min_words": 0,
                "false_interruption_timeout": RESUME_AFTER,
                # What is said over a sentence that can't be interrupted still counts.
                "discard_audio_if_uninterruptible": False,
            },
            preemptive_generation={"enabled": False},
        ),
        # After this long with nobody speaking, the caller is "away": re-prompt, then end.
        user_away_timeout=SILENCE_SECONDS,
        aec_warmup_duration=None,  # would ignore the caller for the first seconds; see is_echo
        conn_options=SPEECH_OPTIONS,
    )


def main() -> None:
    # The LiveKit CLI reads its connection settings from the process environment.
    s = get_settings()
    os.environ.setdefault("LIVEKIT_URL", s.livekit_url)
    os.environ.setdefault("LIVEKIT_API_KEY", s.livekit_api_key)
    os.environ.setdefault("LIVEKIT_API_SECRET", s.livekit_api_secret.get_secret_value())
    # On a deploy (SIGTERM) the worker takes no new calls and waits for live ones to finish.
    server.update_options(
        num_idle_processes=s.worker_idle_processes,
        drain_timeout=s.worker_drain_timeout_seconds,
        shutdown_process_timeout=SHUTDOWN_LIMIT,
    )
    server.max_calls = s.worker_max_calls
    cli.run_app(server)


if __name__ == "__main__":
    main()
