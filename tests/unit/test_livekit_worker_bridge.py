"""The bridge between LiveKit's voice pipeline and the platform runtime (no LiveKit server)."""

from __future__ import annotations

import uuid
from typing import Any

from livekit.agents import llm

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.providers.llm.scripted import ScriptedLLMProvider
from voice_platform.runtime.llm import LLMResponse, StopReason, ToolCall
from voice_platform.runtime.session import SAY_TRANSFER, CallSession, SessionIdentity, TurnAction
from voice_platform.tools.builtin import BUILTIN_TOOLS
from voice_platform.tools.gateway import ToolGateway
from voice_platform.tools.registry import ToolRegistry
from voice_platform.voice.livekit_worker import (
    RESUME_AFTER,
    PlatformAgent,
    greeting_parts,
    resume_after,
    was_heard,
)


class FakeRecorder:
    def __init__(self) -> None:
        self.turns: list[tuple[str | None, str, int]] = []

    def record_turn(
        self, caller_text: str | None, result: Any, *, turns: int, intent: str | None
    ) -> None:
        self.turns.append((caller_text, result.say, turns))

    async def record(self, record: Any) -> None:
        return None


def make_agent(steps: list[Any], transfer_number: str = "") -> tuple[PlatformAgent, FakeRecorder]:
    config = AgentConfig.model_validate(
        {
            "business": {"name": "Diner"},
            "tools": [{"name": "transfer_to_human"}],
            "escalation": {"transfer_number": transfer_number},
        }
    )
    registry = ToolRegistry(BUILTIN_TOOLS)
    recorder = FakeRecorder()
    runtime = CallSession(
        SessionIdentity(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "Desk", "c1"),
        config,
        ScriptedLLMProvider(steps),
        registry,
        ToolGateway(registry, recorder),
    )
    runtime.greeting()
    return PlatformAgent(runtime, recorder), recorder  # type: ignore[arg-type]


def ctx_with(*user_lines: str) -> llm.ChatContext:
    ctx = llm.ChatContext.empty()
    for line in user_lines:
        ctx.add_message(role="user", content=line)
    return ctx


async def collect(agent: PlatformAgent, ctx: llm.ChatContext) -> list[str]:
    return [chunk async for chunk in agent.llm_node(ctx, [], None)]  # type: ignore[arg-type]


async def test_caller_turn_drives_the_runtime_and_is_recorded() -> None:
    agent, recorder = make_agent(
        [
            LLMResponse(text="We open at nine.", stop_reason=StopReason.END),
            LLMResponse(text="Until ten.", stop_reason=StopReason.END),
        ]
    )
    ctx = ctx_with("When do you open?")
    assert await collect(agent, ctx) == ["We open at nine."]
    ctx.add_message(role="assistant", content="We open at nine.")
    ctx.add_message(role="user", content="And close?")
    # Only what's new is handled; earlier lines are never answered twice.
    assert await collect(agent, ctx) == ["Until ten."]
    assert recorder.turns == [
        ("When do you open?", "We open at nine.", 1),
        ("And close?", "Until ten.", 2),
    ]
    assert agent.pending_action is None


async def test_words_said_in_pieces_are_never_dropped() -> None:
    """The caller paused mid-sentence: the first piece was interrupted by the second before
    it was handled. Both pieces reach the runtime, once, as one turn."""
    agent, recorder = make_agent(
        [LLMResponse(text="Sunday at 8, sure.", stop_reason=StopReason.END)]
    )
    ctx = ctx_with("I want a table on Sunday", "at 8 pm")
    assert await collect(agent, ctx) == ["Sunday at 8, sure."]
    assert recorder.turns == [("I want a table on Sunday at 8 pm", "Sunday at 8, sure.", 1)]
    assert await collect(agent, ctx) == []  # nothing new: no second reply


async def test_a_started_turn_finishes_even_if_the_caller_speaks_again() -> None:
    import asyncio

    started = asyncio.Event()
    release = asyncio.Event()
    agent, recorder = make_agent([LLMResponse(text="Booked.", stop_reason=StopReason.END)])
    original = agent._runtime.handle_user_turn

    async def slow(text: str) -> Any:
        started.set()
        await release.wait()
        return await original(text)

    agent._runtime.handle_user_turn = slow  # type: ignore[method-assign]
    task = asyncio.ensure_future(collect(agent, ctx_with("Yes, book it")))
    await started.wait()
    task.cancel()  # the caller spoke again: LiveKit cancels this reply
    release.set()
    await asyncio.sleep(0.05)
    assert recorder.turns == [("Yes, book it", "Booked.", 1)]  # handled all the same


async def test_transfer_decision_is_handed_to_the_worker() -> None:
    agent, _ = make_agent(
        [
            LLMResponse(
                text="",
                stop_reason=StopReason.TOOL_USE,
                tool_calls=(ToolCall("t", "transfer_to_human", {"reason": "asked"}),),
            ),
            # Not used: a small model has read the tool's answer out to the caller here.
            LLMResponse(text="Approved. The caller is put through.", stop_reason=StopReason.END),
        ],
        transfer_number="+14155550123",
    )
    out = await collect(agent, ctx_with("Put me through to a person"))
    assert out == [SAY_TRANSFER]
    assert agent.pending_action is not None
    assert agent.pending_action.action is TurnAction.TRANSFER


def test_only_a_recording_notice_has_to_be_heard_out() -> None:
    text = "Hi, this is Diner. I'm an AI assistant. This call is recorded. How can I help?"
    assert greeting_parts(text, "") == ("", text)
    fixed, rest = greeting_parts(text, "This call is recorded.")
    assert fixed.endswith("This call is recorded.")
    assert rest == "How can I help?"
    # The notice was changed for speech and can't be found: nothing may be cut off.
    assert greeting_parts(text, "This call is being taped.") == (text, "")


def test_was_the_notice_heard_before_the_caller_cut_in() -> None:
    text = "Hi, this is Diner. I'm an AI assistant. How can I help?"
    assert not was_heard("I'm an AI assistant.", text, 1.0)
    assert was_heard("I'm an AI assistant.", text, 4.0)
    assert was_heard("Something the greeting never says.", text, 0.0)


async def test_a_notice_the_caller_cut_off_comes_with_the_next_reply() -> None:
    agent, recorder = make_agent(
        [
            LLMResponse(text="We open at nine.", stop_reason=StopReason.END),
            LLMResponse(text="Until ten.", stop_reason=StopReason.END),
        ]
    )
    agent.owed_notice = "I'm an AI assistant."
    ctx = ctx_with("When do you open?")
    assert await collect(agent, ctx) == ["I'm an AI assistant. We open at nine."]
    ctx.add_message(role="user", content="And close?")
    assert await collect(agent, ctx) == ["Until ten."]  # once
    assert recorder.turns[0][1] == "I'm an AI assistant. We open at nine."


def test_a_paused_sentence_waits_as_long_as_speech_to_text_needs() -> None:
    assert resume_after([]) == RESUME_AFTER
    assert resume_after([0.4, 0.5]) == 1.5  # a fast online service
    assert resume_after([1.8, 2.8]) > 2.8  # a busy computer
    assert resume_after([30.0]) == 6.0
    assert resume_after([5.0, 1, 1, 1, 1, 1]) == 1.5  # an old slow one no longer counts
