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
import json
import os
import time
import uuid
from collections.abc import AsyncIterable
from datetime import UTC, datetime
from typing import Any

from livekit import rtc
from livekit.agents import (
    Agent,
    AgentServer,
    AgentSession,
    JobContext,
    JobProcess,
    ModelSettings,
    TurnHandlingOptions,
    cli,
    llm,
    stt,
)
from livekit.plugins import silero

from voice_platform.calls.recorder import CallRecorder
from voice_platform.calls.service import (
    CallSetupError,
    LoadedCall,
    create_inbound_call,
    is_inbound_dispatch,
    load_call,
)
from voice_platform.infrastructure import models_registry  # noqa: F401  (all tables known to the ORM)
from voice_platform.infrastructure.database import create_engine, create_sessionmaker
from voice_platform.integrations.resolve import (
    active_integrations,
    custom_tools,
    mcp_tools_for,
    scheduling_for,
)
from voice_platform.integrations.service import messaging_for
from voice_platform.knowledge.retrieval import CallKnowledge, KnowledgeRetriever
from voice_platform.providers.embeddings.factory import build_embedding_provider
from voice_platform.providers.llm.factory import build_llm_provider, preload_llm_provider
from voice_platform.providers.telephony.livekit_provider import LiveKitProvider
from voice_platform.runtime.llm import Usage
from voice_platform.runtime.outcome import call_outcome
from voice_platform.runtime.session import CallSession, SessionIdentity, TurnAction, TurnResult
from voice_platform.shared.config import Settings, get_settings
from voice_platform.shared.crypto import SecretBox
from voice_platform.shared.logging import configure_logging, get_logger
from voice_platform.telephony.ports import CallNotAnswered, TelephonyError
from voice_platform.tools.catalog import PLATFORM_TOOLS
from voice_platform.tools.gateway import ToolGateway
from voice_platform.tools.registry import ToolRegistry
from voice_platform.usage.costing import CallCost, PriceBook, call_usage, transport_provider
from voice_platform.voice.speech_stack import (
    build_fallback_tts,
    build_stt,
    build_tts,
    stt_identity,
    tts_identity,
)
from voice_platform.voice.transcript_filter import is_noise

log = get_logger(__name__)
_background: set[asyncio.Future[None]] = set()  # keeps fire-and-forget tasks referenced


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

    async def llm_node(
        self,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool],
        model_settings: ModelSettings,
    ) -> AsyncIterable[str]:
        del tools, model_settings
        # Everything the caller said that the runtime hasn't handled yet, in order. A caller
        # who pauses mid-sentence ("a table for Sunday... at 8") produces two turns; if the
        # second one interrupts the first before it was handled, both parts are used.
        unheard = [
            item
            for item in chat_ctx.items
            if isinstance(item, llm.ChatMessage)
            and item.role == "user"
            and item.id not in self._heard
            and (item.text_content or "").strip()
        ]
        if not unheard:
            return
        # Shielded: once started, a turn always finishes (a booking or message is never left
        # half-done because the caller spoke again). Only the spoken reply is dropped.
        result = await asyncio.shield(self._handle(unheard))
        if result is not None and result.say:
            yield result.say

    async def stt_node(
        self, audio: AsyncIterable[rtc.AudioFrame], model_settings: ModelSettings
    ) -> AsyncIterable[stt.SpeechEvent]:
        """The provider's transcripts, minus the ones that are noise rather than speech
        (subtitle phrases a model "hears" in line noise). A dropped transcript is treated
        as if nothing was said: no turn, no interruption."""
        async for event in Agent.default.stt_node(self, audio, model_settings):
            if (
                event.type
                in (stt.SpeechEventType.FINAL_TRANSCRIPT, stt.SpeechEventType.INTERIM_TRANSCRIPT)
                and event.alternatives
                and is_noise(event.alternatives[0].text)
            ):
                if event.type is stt.SpeechEventType.FINAL_TRANSCRIPT:
                    log.info("worker.transcript_dropped_as_noise")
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
            await self._recorder.record_turn(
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


# Processes kept warm so a call doesn't wait ~4 s for one to start (WORKER_IDLE_PROCESSES).
server = AgentServer(num_idle_processes=1)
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
    *,
    channel: str,
    duration_seconds: float,
    model_usage: list[Any],
    usage_by_tier: dict[str, Usage],
    at: datetime,
) -> CallCost:
    """What the call used, priced from the book in effect at `at`."""
    stt_seconds, tts_chars = speech_used(model_usage)
    tier_model = {
        "fast": settings.llm_model_fast,
        "balanced": settings.llm_model_balanced,
        "deep": settings.llm_model_deep,
    }
    llm_lines = [
        (
            settings.llm_provider,
            tier_model.get(tier) or tier,
            u.input_tokens,
            u.cache_read_tokens,
            u.cache_write_tokens,
            u.output_tokens,
        )
        for tier, u in usage_by_tier.items()
    ]
    lines = call_usage(
        duration_seconds=duration_seconds,
        channel=channel,
        transport=transport_provider(settings.livekit_url),
        stt=(*stt_identity(settings), stt_seconds),
        tts=(*tts_identity(settings), tts_chars),
        llm=llm_lines,
    )
    return book.price(lines, at)


async def _warm(warm_up: Any) -> None:
    try:
        await warm_up()
    except Exception as exc:  # warming is best-effort; the call goes on without it
        log.warning("worker.warm_up_failed", error=type(exc).__name__)


_TRANSFER_FAILED_MESSAGE = (
    "I'm sorry, I couldn't reach anyone right now. I can take a message so they can call you back."
)
CALLEE_IDENTITY = "callee"
SILENCE_SECONDS = 10.0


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


def _knowledge_service(settings: Settings, sm: Any, loaded: LoadedCall) -> dict[str, Any]:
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
        build_embedding_provider(settings),
        min_similarity=settings.effective_min_similarity,
    )
    return {"knowledge": CallKnowledge(retriever, loaded.organization_id, kb_ids)}


_UNROUTED_MESSAGE = "Sorry, this number isn't taking calls right now. Please try again later."


async def _answer_phone_call(
    ctx: JobContext, sm: Any, settings: Settings, metadata: dict[str, Any]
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
    try:
        return await create_inbound_call(
            sm,
            metadata,
            room_name=ctx.room.name,
            from_number=attrs.get("sip.phoneNumber"),
            to_number=attrs.get("sip.trunkPhoneNumber"),
        )
    except CallSetupError as exc:
        if exc.code in ("no_agent", "not_published"):
            # Answered but nobody to talk to: say so instead of dead air, then hang up.
            apology: AgentSession[Any] = AgentSession(tts=build_fallback_tts(settings))
            await apology.start(room=ctx.room, agent=Agent(instructions=""))
            handle = apology.say(_UNROUTED_MESSAGE, allow_interruptions=False)
            await handle.wait_for_playout()
            await apology.aclose()
        raise


@server.rtc_session(agent_name=get_settings().livekit_agent_name)
async def entrypoint(ctx: JobContext) -> None:
    settings = _settings()
    engine = create_engine(settings)
    sm = create_sessionmaker(engine)
    try:
        metadata = json.loads(ctx.job.metadata or "{}")
        if is_inbound_dispatch(metadata):
            loaded = await _answer_phone_call(ctx, sm, settings, metadata)
        else:
            loaded = await load_call(sm, metadata)
    except (CallSetupError, json.JSONDecodeError) as exc:
        log.warning("worker.call_rejected", reason=str(exc), room=ctx.room.name)
        await engine.dispose()
        ctx.shutdown(reason="call not found")
        return

    recorder = CallRecorder(sm, loaded.organization_id, loaded.call_id)
    telephony = LiveKitProvider(settings)
    if loaded.direction == "outbound":
        if not loaded.outbound_trunk_id or not loaded.to_number:
            await recorder.end(status="failed", end_reason="outbound_not_set_up")
            await engine.dispose()
            ctx.shutdown(reason="outbound not set up")
            return
        await ctx.connect()
        await recorder.event("outbound_dialing")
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
            await recorder.event(
                "outbound_not_answered", reason=exc.reason, sip_status=exc.sip_status
            )
            await recorder.end(status="failed", end_reason=f"not_answered_{exc.reason}")
            await engine.dispose()
            ctx.shutdown(reason="not answered")
            return
        await ctx.wait_for_participant(identity=CALLEE_IDENTITY)
        await recorder.event(
            "outbound_answered", ring_seconds=round(time.perf_counter() - dial_started, 1)
        )
    integrations = await active_integrations(sm, loaded.organization_id)
    box = SecretBox.from_settings(settings)
    own = custom_tools(box, loaded.organization_id, integrations, {t.name for t in PLATFORM_TOOLS})
    external = await mcp_tools_for(
        box,
        loaded.organization_id,
        integrations,
        {t.name for t in (*PLATFORM_TOOLS, *own)},
    )
    registry = ToolRegistry([*PLATFORM_TOOLS, *own, *external])
    llm_provider = build_llm_provider(settings)
    warm_up = getattr(llm_provider, "warm_up", None)
    if warm_up is not None:
        # A local model may be unloaded; load it while the greeting plays, not on turn one.
        task = asyncio.ensure_future(_warm(warm_up))
        _background.add(task)
        task.add_done_callback(_background.discard)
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
                sm,
                loaded.organization_id,
                loaded.config,
                integrations,
                app=settings,
                box=SecretBox.from_settings(settings),
            ),
            "messaging": messaging_for(
                sm, SecretBox.from_settings(settings), loaded.organization_id, integrations
            ),
            **_knowledge_service(settings, sm, loaded),
        },
    )
    agent = PlatformAgent(runtime, recorder)
    adv = loaded.config.advanced
    session: AgentSession[Any] = AgentSession(
        stt=build_stt(settings, loaded.config),
        tts=build_tts(settings, loaded.config),
        vad=ctx.proc.userdata["vad"],
        llm=_RuntimeDrivenLLM(),
        turn_handling=TurnHandlingOptions(
            turn_detection="vad",
            endpointing={
                "mode": "fixed",
                "min_delay": adv.endpointing_min_delay_ms / 1000,
                "max_delay": adv.endpointing_max_delay_ms / 1000,
            },
            interruption={
                "enabled": adv.interruptions_enabled,
                # Adaptive (model-based) interruption is a LiveKit Cloud feature; locally use VAD.
                "mode": "vad",
                "min_words": adv.min_interruption_words,
            },
            preemptive_generation={"enabled": False},
        ),
        # After this long with nobody speaking, the caller is "away": re-prompt, then end.
        user_away_timeout=SILENCE_SECONDS,
    )

    end_reason = {"value": "caller_hung_up", "status": "completed"}
    recording: dict[str, str] = {}
    started: dict[str, float] = {}  # monotonic time the call was answered
    response_ms: list[float] = []  # caller stops speaking -> agent starts, per reply

    async def save_cost() -> None:
        if "at" not in started:
            return
        try:
            cost = call_cost(
                settings,
                PriceBook.load(settings.price_book_path),
                channel=loaded.channel,
                duration_seconds=time.monotonic() - started["at"],
                model_usage=list(session.usage.model_usage),
                usage_by_tier=runtime.usage_by_tier,
                at=datetime.now(UTC),
            )
            await recorder.save_cost(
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
        try:
            if recording:
                try:
                    await telephony.stop_recording(recording["id"])
                    await recorder.recording_stopped()
                except Exception as exc:
                    log.error("worker.recording_stop_failed", error=type(exc).__name__)
            await save_cost()
            await recorder.end(
                status=end_reason["status"],
                end_reason=end_reason["value"],
                outcome=call_outcome(
                    runtime.state, transferred=end_reason["status"] == "transferred"
                ),
            )
        finally:
            close = getattr(llm_provider, "aclose", None)
            if close is not None:
                await close()
            await engine.dispose()

    ctx.add_shutdown_callback(on_shutdown)

    await session.start(room=ctx.room, agent=agent)
    await recorder.mark_started()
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
                await recorder.recording_started(recording["id"], key)
                await recorder.event("recording_started")
            except Exception as exc:  # a recording problem never stops the call
                log.error("worker.recording_start_failed", error=type(exc).__name__)

        rec_task = asyncio.ensure_future(_start_recording())
        _background.add(rec_task)
        rec_task.add_done_callback(_background.discard)
    greeting = runtime.greeting(outbound=loaded.direction == "outbound")
    await recorder.record_turn(None, greeting, turns=0, intent=None)
    await session.say(greeting.say, allow_interruptions=False, add_to_chat_ctx=False)

    closed = asyncio.Event()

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
            timing = turn_timing(str(role), numbers)
            if "response_ms" in timing:
                response_ms.append(float(timing["response_ms"]))
            if timing:  # shown on the call inspector's timeline
                task = asyncio.ensure_future(recorder.event("turn_timing", **timing))
                _background.add(task)
                task.add_done_callback(_background.discard)

    @session.on("close")
    def _on_close(_: Any) -> None:  # caller hung up or the room went away
        closed.set()

    async def _speak_runtime(result: TurnResult) -> None:
        await recorder.record_turn(
            None, result, turns=runtime.state.turns, intent=runtime.state.intent
        )
        if result.say:
            await session.say(result.say, allow_interruptions=False, add_to_chat_ctx=False)
        if result.action is not TurnAction.CONTINUE:
            agent.pending_action = result

    silence_task: dict[str, asyncio.Future[None]] = {}

    async def _while_silent() -> None:
        # Re-prompt every SILENCE_SECONDS while the caller stays quiet; the runtime decides
        # when to give up (max_silence_reprompts) and returns END_CALL.
        try:
            while session.user_state == "away" and agent.pending_action is None:
                if closed.is_set():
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

    # Act on transfer / end-of-call decisions after the reply has been spoken.
    while not closed.is_set():
        try:
            await asyncio.wait_for(closed.wait(), timeout=0.25)
        except TimeoutError:
            pass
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
        if action.action is TurnAction.TRANSFER:
            destination = loaded.config.escalation.transfer_number
            reason = action.handoff.reason if action.handoff else None
            caller = _sip_participant(ctx)
            if loaded.channel != "phone" or caller is None or not destination:
                # Browser test calls end with the handoff logged; there is no line to hand over.
                end_reason.update(value="transferred_to_human", status="transferred")
                log.info("worker.transfer_requested", call_id=str(loaded.call_id), reason=reason)
                break
            await recorder.event("transfer_started", reason=reason)
            try:
                await telephony.transfer_call(
                    room=ctx.room.name,
                    participant_identity=caller.identity,
                    destination=destination,
                )
            except TelephonyError as exc:
                why = exc.reason if isinstance(exc, CallNotAnswered) else "failed"
                log.warning("worker.transfer_failed", call_id=str(loaded.call_id), reason=why)
                await recorder.event("transfer_failed", reason=why)
                agent.pending_action = None
                handle = session.say(_TRANSFER_FAILED_MESSAGE, allow_interruptions=False)
                await handle.wait_for_playout()
                continue
            await recorder.event("transferred", reason=reason)
            end_reason.update(value="transferred_to_human", status="transferred")
        else:
            end_reason.update(value="agent_ended_call", status="completed")
        break
    ctx.shutdown(reason=end_reason["value"])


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
    )
    cli.run_app(server)


if __name__ == "__main__":
    main()
