"""Deterministic workflows: order of questions, answer checks, confirmation, action."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from test_call_session import session, text, tools

from voice_platform.agent_tests.runner import SandboxCalendar
from voice_platform.agents.config_schema import AgentConfig, DayHours, WorkflowStep
from voice_platform.integrations.diary import CalendarSettings
from voice_platform.integrations.ports import BookingRequest
from voice_platform.runtime.workflow import check_answer, head_count, matches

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
            text("We close at six. What's your name?"),
            tools(("update_state", {"slots": {"phone": "call me maybe"}})),
            text("Sorry, what's the number?"),
        ],
        workflows=[CALLBACK],
    )
    s.greeting()
    await s.handle_user_turn("When do you close, and can someone call me back?")
    assert s.state.workflow_key == "callback"
    assert "What's your name?" in s.state.workflow_note
    # The instruction reaches the model in the call-state block.
    assert "What's your name?" in llm.requests[-1].system[-1].text

    asked = len(llm.requests)
    r = await s.handle_user_turn("Raj Kumar")
    assert r.say == "Thank you. What number should we call?"
    assert len(llm.requests) == asked  # a plain answer: the next question needs no model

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
            text("We're open till six. What's your name?"),
            text("Six. Best number?"),
        ],
        workflows=[CALLBACK],
    )
    s.greeting()
    await s.handle_user_turn("I would like a callback please, how late are you open?")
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


BOOKING = {
    "key": "reservation",
    "name": "Table booking",
    "triggers": ["reservation"],
    "steps": [
        {"slot": "date", "question": "Which day?", "kind": "date"},
        {"slot": "time", "question": "What time?", "kind": "time"},
        {"slot": "party_size", "question": "For how many people?", "kind": "number"},
    ],
    "done_message": "",
}


async def test_dates_and_times_said_before_being_asked_are_kept() -> None:
    s, _, _, _ = session(
        [text("Lovely. What time?"), text("Perfect. For how many?"), text("Great.")],
        workflows=[BOOKING],
    )
    s.greeting()
    await s.handle_user_turn("I want a reservation for Thursday.")
    assert s.state.slots.get("date")  # kept from the first sentence
    assert "What time?" in (s.state.workflow_note or "")

    await s.handle_user_turn("1130 Morning")
    assert s.state.slots["time"] == "11:30"
    assert "For how many people?" in (s.state.workflow_note or "")


async def test_a_time_given_while_asked_for_the_day_is_kept() -> None:
    s, _, _, _ = session(
        [text("Sure, which day?"), text("Got it, which day?"), text("Great.")],
        workflows=[BOOKING],
    )
    s.greeting()
    await s.handle_user_turn("Can I make a reservation?")
    await s.handle_user_turn("Yes, 11 AM if that's free.")
    assert s.state.slots["time"] == "11:00"
    assert "date" not in s.state.slots
    assert "Which day?" in (s.state.workflow_note or "")


async def test_a_head_count_said_up_front_is_kept() -> None:
    s, _, _, _ = session([text("Lovely. What time?"), text("Great.")], workflows=[BOOKING])
    s.greeting()
    await s.handle_user_turn("I'd like a reservation for four on Saturday")
    assert s.state.slots["party_size"] == "4"
    assert s.state.slots.get("date")
    assert "time" not in s.state.slots


@pytest.mark.parametrize(
    "said,expected",
    [
        ("a table for four on Thursday at 7:30 pm", "4"),
        ("party of 6", "6"),
        ("two of us", "2"),
        ("for 8 pm", None),  # a time, not a head count
        ("for 7:30", None),
        ("for tomorrow", None),
    ],
)
def test_head_count(said: str, expected: str | None) -> None:
    assert head_count(said) == expected


async def _with_calendar(s: Any) -> Any:
    """Half-hourly tables from 7 pm; 8 pm on Monday is taken."""
    hours = [DayHours(open=time(19), close=time(23))]
    business = s.config.business.model_copy(update={"hours": {"mon": hours}})
    config = s.config.model_copy(update={"business": business})
    cal = SandboxCalendar(
        config, CalendarSettings(reservation_minutes=30, seats_per_slot=2), s._clock
    )
    today = cal.diary.today
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    at = datetime.combine(monday, time(20), ZoneInfo("Asia/Kolkata"))
    await cal.book(BookingRequest("reservation", at, 2, "Raj", None, "", "", None, "k"))
    s._services["scheduling"] = cal
    return s


async def test_a_taken_time_is_found_in_code_and_free_times_are_offered() -> None:
    s, _, _, _ = session([text("Lovely, what time?"), text("I'll check.")], workflows=[BOOKING])
    await _with_calendar(s)
    s.greeting()
    await s.handle_user_turn("A reservation for next Monday please")
    r = await s.handle_user_turn("8 pm")
    assert (
        r.say == "Sorry, 8 pm isn't free. I can do 7:30 pm or 8:30 pm. Which would suit you better?"
    )
    assert "time" not in s.state.slots
    assert s.state.workflow_awaiting == "time"


async def test_details_from_the_caller_are_not_overwritten_by_the_model() -> None:
    s, _, _, _ = session(
        [
            text("Lovely, how many people?"),
            tools(("update_state", {"slots": {"time": "20:00"}})),
            text("Great, how many?"),
        ],
        workflows=[BOOKING],
    )
    s.greeting()
    await s.handle_user_turn("A reservation for Monday at 8:30 pm")
    await s.handle_user_turn("hmm let me think")
    assert s.state.slots["time"] == "20:30"


async def test_a_promise_to_check_is_replaced_by_the_next_question() -> None:
    s, _, _, _ = session([text("Let me check that for you, one moment.")], workflows=[BOOKING])
    s.greeting()
    r = await s.handle_user_turn("Can I make a reservation, and do you have parking?")
    assert r.say == "Which day?"
