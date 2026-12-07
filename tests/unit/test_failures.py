"""What the caller gets when something behind the agent breaks (no network, no server)."""

from __future__ import annotations

import asyncio
import json
import uuid
import wave
from typing import Any

import httpx
import pytest
from livekit.agents import CloseReason, FlushSentinel, llm
from sqlalchemy import exc as sa_exc

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.infrastructure.database import is_outage
from voice_platform.integrations.models import Integration
from voice_platform.integrations.resolve import custom_tools, mcp_tools_for, scheduling_for
from voice_platform.integrations.service import messaging_for
from voice_platform.providers.llm.ollama_provider import OllamaLLMProvider
from voice_platform.runtime.llm import (
    LLMRequest,
    LLMResponse,
    LLMUnavailableError,
    Message,
    StopReason,
    ToolCall,
)
from voice_platform.runtime.session import (
    SAY_GOODBYE_TROUBLE,
    SAY_TROUBLE,
    CallSession,
    SessionIdentity,
    TurnAction,
)
from voice_platform.shared.config import Settings
from voice_platform.shared.crypto import SecretBox, generate_key
from voice_platform.tools.builtin import BUILTIN_TOOLS
from voice_platform.tools.gateway import ToolGateway
from voice_platform.tools.registry import ToolRegistry
from voice_platform.voice import livekit_worker as worker
from voice_platform.voice.clips import CLIP_DIR, CLIP_TEXT, clip_audio


def said(text: str) -> LLMResponse:
    return LLMResponse(text=text, stop_reason=StopReason.END)


class FlakyLLM:
    """Runs the given behaviours in order; the last one repeats."""

    name = "flaky"

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if step == "hang":
            await asyncio.sleep(60)
        if isinstance(step, Exception):
            raise step
        assert isinstance(step, LLMResponse)
        return step


class Audit:
    def __init__(self, fails: bool = False) -> None:
        self.fails = fails

    async def record(self, record: Any) -> None:
        if self.fails:
            raise RuntimeError("bug in the audit step")


def session(
    model: FlakyLLM, *, budget: float | None = None, transfer: str = "", audit_fails: bool = False
) -> CallSession:
    config = AgentConfig.model_validate(
        {
            "business": {"name": "Diner"},
            "tools": [{"name": "transfer_to_human"}],
            "escalation": {"transfer_number": transfer},
        }
    )
    registry = ToolRegistry(BUILTIN_TOOLS)
    s = CallSession(
        SessionIdentity(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "Desk", "c1"),
        config,
        model,
        registry,
        ToolGateway(registry, Audit(audit_fails)),
        reply_budget_seconds=budget,
    )
    s.greeting()
    return s


# ---------------------------------------------------------------- the model


async def test_model_down_is_said_then_the_call_ends_instead_of_going_round() -> None:
    s = session(FlakyLLM(LLMUnavailableError("down")))
    for _ in range(2):
        r = await s.handle_user_turn("Do you have a table?")
        assert r.say.startswith(SAY_TROUBLE) and r.action is TurnAction.CONTINUE
    r = await s.handle_user_turn("Hello?")
    assert (r.say, r.action) == (SAY_GOODBYE_TROUBLE, TurnAction.END_CALL)
    assert r.failed and r.end_reason == "model_unavailable"


async def test_model_down_hands_over_when_there_is_someone() -> None:
    s = session(FlakyLLM(LLMUnavailableError("down")), transfer="+919800000000")
    await s.handle_user_turn("Hi")
    r = await s.handle_user_turn("Hi?")
    assert r.action is TurnAction.TRANSFER


async def test_a_recovered_model_starts_the_count_again() -> None:
    down = LLMUnavailableError("down")
    # Two models are tried per failed turn (balanced, then fast).
    s = session(FlakyLLM(down, down, down, down, said("We open at nine."), down))
    await s.handle_user_turn("one")
    await s.handle_user_turn("two")
    assert (await s.handle_user_turn("three")).say == "We open at nine."
    assert (await s.handle_user_turn("four")).action is TurnAction.CONTINUE


async def test_a_hanging_model_is_cut_off_and_the_next_one_answers() -> None:
    model = FlakyLLM("hang", said("We open at nine."))
    r = await asyncio.wait_for(session(model, budget=0.5).handle_user_turn("When?"), 2)
    assert r.say == "We open at nine."
    assert [q.tier for q in model.requests] == ["balanced", "fast"]


async def test_all_models_hanging_stays_within_the_budget() -> None:
    r = await asyncio.wait_for(session(FlakyLLM("hang"), budget=0.4).handle_user_turn("When?"), 1.5)
    assert r.say.startswith(SAY_TROUBLE)


async def test_a_bug_mid_turn_still_gets_a_reply_and_leaves_usable_history() -> None:
    ask = LLMResponse(
        text="",
        stop_reason=StopReason.TOOL_USE,
        tool_calls=(ToolCall(id="t1", name="transfer_to_human", arguments={"reason": "x"}),),
    )
    s = session(FlakyLLM(ask, said("Sure.")), audit_fails=True)
    r = await s.handle_user_turn("Hi")
    assert r.say.startswith(SAY_TROUBLE)
    assert {"type": "turn_failed", "error": "RuntimeError"} in r.events
    assert not any(m.tool_calls for m in s.history)  # no tool request left without a result
    assert (await s.handle_user_turn("Again?")).say == "Sure."


@pytest.mark.parametrize("body", ["<html>bad gateway</html>", '{"message": "cut', "[]"])
async def test_an_unreadable_answer_counts_as_the_model_being_down(body: str) -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url="postgresql://u:p@localhost/db",  # type: ignore[arg-type]
        redis_url="redis://localhost",  # type: ignore[arg-type]
        app_secret_key="x" * 40,  # type: ignore[arg-type]
        llm_provider="ollama",
        llm_model_balanced="m",
    )
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
    provider = OllamaLLMProvider(
        settings, httpx.AsyncClient(transport=transport, base_url="http://model")
    )
    request = LLMRequest(system=(), messages=(Message(role="user", text="Hi"),), tier="balanced")
    with pytest.raises(LLMUnavailableError):
        await provider.complete(request)


# ---------------------------------------------------------------- speech


def test_one_speech_failure_is_a_blip_two_in_a_row_is_an_outage() -> None:
    f = worker.SpeechFaults()
    assert f.take() is None
    f.failed("stt_error")
    assert f.take() == ("stt", False)
    assert f.take() is None  # dealt with once
    f.heard()
    f.failed("stt_error")
    assert f.take() == ("stt", False)
    f.failed("stt_error")
    assert f.take() == ("stt", True)
    f.failed("tts_error")  # counted separately
    assert f.take() == ("tts", False)


def test_a_dropped_call_is_not_recorded_as_the_caller_hanging_up() -> None:
    assert worker.unexpected_end(CloseReason.PARTICIPANT_DISCONNECTED) is None
    assert worker.unexpected_end(CloseReason.JOB_SHUTDOWN) == "connection_lost"
    left = CloseReason.PARTICIPANT_DISCONNECTED
    assert worker.unexpected_end(left, link_lost=True) == "connection_lost"
    assert worker.unexpected_end(CloseReason.ERROR) == "speech_unavailable"


async def test_every_spoken_fallback_is_recorded_and_playable() -> None:
    assert {p.stem for p in CLIP_DIR.glob("*.wav")} == {c.value for c in CLIP_TEXT}
    for clip in CLIP_TEXT:
        with wave.open(str(CLIP_DIR / f"{clip.value}.wav"), "rb") as w:
            assert (w.getnchannels(), w.getsampwidth()) == (1, 2)
        seconds = sum([f.duration async for f in clip_audio(clip)])
        assert 1 < seconds < 10


async def test_a_slow_reply_is_announced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "HOLD_ON_AFTER", 0.05)

    class Slow(FlakyLLM):
        async def complete(self, request: LLMRequest) -> LLMResponse:
            await asyncio.sleep(0.2)
            return await super().complete(request)

    class Recorder:
        def record_turn(self, *_: Any, **__: Any) -> None: ...

    agent = worker.PlatformAgent(session(Slow(said("Nine."))), Recorder())  # type: ignore[arg-type]
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content="When do you open?")
    out = [c async for c in agent.llm_node(ctx, [], None)]  # type: ignore[arg-type]
    assert out[0] == worker.HOLD_ON and isinstance(out[1], FlushSentinel) and out[2] == "Nine."


# ---------------------------------------------------------------- database, integrations


def test_outages_are_told_apart_from_refused_statements() -> None:
    assert is_outage(ConnectionRefusedError())
    assert is_outage(TimeoutError())
    assert is_outage(sa_exc.TimeoutError())
    assert is_outage(sa_exc.InterfaceError("x", None, Exception()))
    assert not is_outage(sa_exc.IntegrityError("x", None, Exception()))
    assert not is_outage(sa_exc.ProgrammingError("x", None, Exception()))
    assert not is_outage(FileNotFoundError())
    assert not is_outage(ValueError())


def _row(provider: str, **kw: Any) -> Integration:
    return Integration(
        id=uuid.uuid4(), organization_id=uuid.uuid4(), provider=provider, status="active", **kw
    )


async def test_broken_integrations_are_left_out_not_fatal() -> None:
    """Credentials saved under another key, settings that no longer validate: the call
    goes on with everything else."""
    box = SecretBox([generate_key()])
    foreign = SecretBox([generate_key()]).encrypt(json.dumps({"bearer_token": "x"}))
    org = uuid.uuid4()
    rows = [
        _row("custom_api", settings={}, credentials_encrypted=foreign),
        _row("mcp_server", settings={"url": 5}, credentials_encrypted=foreign),
        _row("twilio_sms", settings={}, credentials_encrypted=foreign),
        _row("google_calendar", settings={}, credentials_encrypted=foreign),
    ]
    assert custom_tools(box, org, rows, set()) == []
    assert await mcp_tools_for(box, org, rows, set()) == []
    assert messaging_for(None, box, org, rows) is None  # type: ignore[arg-type]

    class App:
        google_oauth_client_id = "id"
        google_oauth_client_secret = None

    config = AgentConfig.model_validate({"business": {"name": "Diner"}})
    calendar = await scheduling_for(
        None,  # type: ignore[arg-type]
        org,
        config,
        rows,
        app=App(),  # type: ignore[arg-type]
        box=box,
    )
    assert type(calendar).__name__ == "NativeCalendar"
