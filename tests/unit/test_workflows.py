"""Deterministic workflows: order of questions, answer checks, confirmation, action."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from test_call_session import session, text, tools

from voice_platform.agents.config_schema import AgentConfig, WorkflowStep
from voice_platform.runtime.workflow import check_answer, matches

CALLBACK = {
    "key": "callback",
    "name": "Callback request",
    "triggers": ["callback"],
    "steps": [
        {"slot": "name", "question": "What's your name?", "kind": "name"},
        {"slot": "phone", "question": "What number should we call?", "kind": "phone"},
        {"slot": "topic", "question": "What is it about?"},
    ],
    "action": {
        "tool": "take_message",
        "arguments": {"caller_name": "{name}", "callback_number": "{phone}", "message": "{topic}"},
    },
    "done_message": "Someone will call back today.",
}


async def test_workflow_drives_questions_checks_answers_and_runs_the_action() -> None:
    s, llm, sink, _ = session(
        [
            tools(("update_state", {"intent": "callback"})),
            text("Sure. What's your name?"),
            tools(("update_state", {"slots": {"name": "Raj Kumar"}})),
            text("Thanks Raj. What number should we call?"),
            tools(("update_state", {"slots": {"phone": "call me maybe"}})),
            text("Sorry, what's the number?"),
            tools(("update_state", {"slots": {"phone": "+919811122233"}})),
            text("And what is it about?"),
            tools(("update_state", {"slots": {"topic": "Question about my order"}})),
            text("Raj, +919811122233, about your order. Is that right?"),
            text("Done, someone will call you back today."),
        ],
        workflows=[CALLBACK],
    )
    s.greeting()
    await s.handle_user_turn("Can someone call me back?")
    assert s.state.workflow_key == "callback"
    assert "What's your name?" in s.state.workflow_note
    # The instruction reaches the model in the call-state block.
    assert "What's your name?" in llm.requests[-1].system[-1].text

    await s.handle_user_turn("Raj Kumar")
    assert "What number should we call?" in s.state.workflow_note

    await s.handle_user_turn("call me maybe")
    assert "phone" not in s.state.slots  # rejected: not a phone number
    assert "What number should we call?" in s.state.workflow_note

    await s.handle_user_turn("+91 98111 22233")
    await s.handle_user_turn("It's about my order")
    assert s.state.workflow_status == "confirming"
    assert s.state.pending_confirmation is not None
    assert sink.saved == []  # nothing happens before the caller says yes

    await s.handle_user_turn("Yes, that's right")
    assert s.state.workflow_status == "done"
    assert len(sink.saved) == 1
    assert sink.saved[0]["caller_name"] == "Raj Kumar"
    assert sink.saved[0]["callback_number"] == "+919811122233"
    assert "Someone will call back today." in s.state.workflow_note


async def test_unavailable_action_offers_message_or_person() -> None:
    wf = {**CALLBACK, "action": {"tool": "create_reservation", "arguments": {}}}
    s, _, _, _ = session(
        [
            tools(
                (
                    "update_state",
                    {
                        "intent": "callback",
                        "slots": {"name": "Asha", "phone": "+919800000001", "topic": "x"},
                    },
                )
            ),
            text("..."),
        ],
        workflows=[wf],
    )
    s.greeting()
    await s.handle_user_turn("Callback please, I'm Asha on +919800000001 about x")
    assert s.state.workflow_status == "unavailable"
    assert "take a message" in s.state.workflow_note


def test_answer_checks() -> None:
    phone = WorkflowStep(slot="p", question="?", kind="phone")
    number = WorkflowStep(slot="n", question="?", kind="number")
    time = WorkflowStep(slot="t", question="?", kind="time")
    date = WorkflowStep(slot="d", question="?", kind="date")
    assert check_answer(phone, "+91 98111 22233") and not check_answer(phone, "tomorrow")
    assert check_answer(number, "four") == "4" and not check_answer(number, "a few")
    assert (
        check_answer(time, "7:30 pm")
        and check_answer(time, "19:30")
        and not check_answer(time, "soon")
    )
    assert check_answer(date, "tomorrow") and not check_answer(date, "2026-02-31")


def test_triggers_and_validation() -> None:
    from voice_platform.agents.config_schema import Workflow

    wf = Workflow.model_validate(CALLBACK)
    assert (
        matches(wf, "callback request") and matches(wf, "Callback") and not matches(wf, "booking")
    )
    bad = {**CALLBACK, "action": {"tool": "take_message", "arguments": {"x": "{nope}"}}}
    with pytest.raises(ValidationError, match="no step collects"):
        Workflow.model_validate(bad)
    with pytest.raises(ValidationError, match="unique"):
        AgentConfig.model_validate({"business": {"name": "X"}, "workflows": [CALLBACK, CALLBACK]})


async def test_code_words_the_readback_and_the_closing_and_keeps_the_action_tool() -> None:
    s, llm, sink, _ = session(
        [
            text("What's your name?"),
            text("Got it. Best number?"),
            text("And what's it about?"),
            text("model text that should be replaced by the fixed readback"),
            text("model text that should be replaced by the fixed closing"),
        ],
        workflows=[CALLBACK],
    )
    s.greeting()
    await s.handle_user_turn("I would like a callback please")
    # The model is not offered the flow's action tool: the runtime runs it.
    assert "take_message" not in {t.name for t in llm.requests[-1].tools}
    await s.handle_user_turn("My name is Raj Kumar")
    await s.handle_user_turn("plus nine one nine eight one one one two two two three three")
    assert s.state.slots["phone"] == "+919811122233"  # spoken digits, kept intact
    r = await s.handle_user_turn("It's about a catering order")
    assert r.say.startswith("Just to confirm: a message from Raj Kumar, call back on +919811122233")
    r = await s.handle_user_turn("Yes")
    assert r.say.startswith("Someone will call back today.") and len(sink.saved) == 1
    assert "take_message" not in {t.name for t in llm.requests[-1].tools}


async def test_cancelling_never_starts_a_booking_flow() -> None:
    booking = {**CALLBACK, "key": "reservation", "name": "Table", "triggers": ["booking", "table"]}
    s, _, _, _ = session([text("Sure, what's the reference?")], workflows=[booking])
    s.greeting()
    await s.handle_user_turn("I need to cancel my booking")
    assert s.state.workflow_key is None
