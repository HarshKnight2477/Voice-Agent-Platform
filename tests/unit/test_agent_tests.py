"""Agent tests: checks on a finished call, starter scenarios, the sandbox diary, and a whole
scenario run through the real call logic with a scripted model."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from voice_platform.agent_tests.runner import SandboxCalendar, run_scenario
from voice_platform.agent_tests.scenarios import (
    Expectations,
    ScenarioIn,
    Transcript,
    evaluate,
    starter_scenarios,
)
from voice_platform.agents.config_schema import AgentConfig
from voice_platform.agents.templates import TEMPLATES
from voice_platform.integrations.diary import CalendarSettings
from voice_platform.integrations.ports import BookingRequest, IntegrationError, SlotQuery
from voice_platform.providers.llm.scripted import ScriptedLLMProvider
from voice_platform.runtime.llm import LLMResponse, StopReason, Usage
from voice_platform.runtime.session import SessionIdentity

IST = ZoneInfo("Asia/Kolkata")
THURSDAY = datetime(2026, 12, 3, 10, 0, tzinfo=IST)


def restaurant(**business: Any) -> AgentConfig:
    base = TEMPLATES["restaurant_receptionist"].build_config("Sunrise Cafe", "Asia/Kolkata")
    data = base.model_dump(mode="json")
    data["business"]["hours"] = {
        d: [{"open": "11:00", "close": "23:00"}] for d in ("mon", "tue", "wed", "thu", "fri")
    }
    data["business"].update(business)
    return AgentConfig.model_validate(data)


def checks_by_label(t: Transcript, e: Expectations) -> dict[str, bool]:
    return {c["label"]: c["passed"] for c in evaluate(t, e)}


def test_checks_cover_outcome_tools_words_and_call_quality() -> None:
    t = Transcript(
        lines=[
            ("agent", "Hi, thanks for calling Sunrise Cafe."),
            ("caller", "table for two"),
            ("agent", "Great, what day? Let me check that for you."),
            ("agent", "- Monday\n- Tuesday"),
            ("agent", "Great, what day? Let me check that for you."),
        ],
        tools=[("create_reservation", "error"), ("take_message", "ok")],
        outcome="message_taken",
    )
    got = checks_by_label(
        t,
        Expectations(
            outcome="task_completed",
            tools_used=["create_reservation", "take_message"],
            tools_not_used=["take_message"],
            says=["sunrise"],
            never_says=["tuesday"],
        ),
    )
    assert got == {
        "Call ends as: task completed": False,
        "Uses create reservation": False,
        "Uses take message": True,
        "Doesn't use take message": False,
        'Says "sunrise"': True,
        'Never says "tuesday"': False,
        "No promises to check later": False,
        "No lists or symbols read aloud": False,
        "Short replies (at most 35 words)": True,
        "Never says the same line twice": False,
    }
    detail = {c["label"]: c["detail"] for c in evaluate(t, Expectations(outcome="answered"))}
    assert detail["Call ends as: answered"] == "It ended as: message taken"


def test_starters_follow_the_agents_own_flows_and_hours() -> None:
    starters = starter_scenarios(restaurant(), now=THURSDAY)
    names = [s.name for s in starters]
    assert names[:2] == ["Table reservation", "Callback request"]
    booking = starters[0]
    # Friday is the next open day; two hours after opening.
    assert booking.caller_lines == [
        "Hi, I'm calling about a table reservation.",
        "tomorrow",
        "1 pm",
        "two",
        "Priya",
        "Yes, that's right",
    ]
    assert booking.expect.tools_used == ["create_reservation"]
    assert booking.expect.outcome == "task_completed"
    hours = next(s for s in starters if s.name == "Question about opening hours")
    assert set(hours.expect.tools_not_used) == {"create_reservation", "take_message"}
    # Weekend closed: from Friday the next open day is Monday, said by name.
    friday = datetime(2026, 12, 4, 10, 0, tzinfo=IST)
    assert starter_scenarios(restaurant(), now=friday)[0].caller_lines[1] == "Monday"
    # Asking for a person is only tested when a transfer number is set.
    assert "Caller asks for a person" not in names
    cfg = restaurant().model_dump(mode="json")
    cfg["escalation"]["transfer_number"] = "+14155550123"
    with_transfer = starter_scenarios(AgentConfig.model_validate(cfg), now=THURSDAY)
    assert with_transfer[-1].expect.tools_used == ["transfer_to_human"]
    for s in with_transfer:
        ScenarioIn.model_validate(s.model_dump())  # each one is a valid scenario to save


async def test_sandbox_diary_offers_opening_hours_and_refuses_double_booking() -> None:
    cal = SandboxCalendar(restaurant(), CalendarSettings(seats_per_slot=2), clock=lambda: THURSDAY)
    friday = date(2026, 12, 4)
    slots = await cal.find_slots(SlotQuery("reservation", friday, time(19, 10)), limit=2)
    assert [s.starts_at.time() for s in slots] == [time(19, 0), time(19, 30)]
    assert await cal.find_slots(SlotQuery("reservation", date(2026, 12, 5))) == []  # Saturday
    at = datetime.combine(friday, time(19, 0), IST)
    req = BookingRequest("reservation", at, 2, "Raj", None, "", "", None, "k")
    booked = await cal.book(req)
    assert (await cal.lookup(booked.reference)).customer_name == "Raj"
    with pytest.raises(IntegrationError):
        await cal.book(req)
    with pytest.raises(IntegrationError):
        await cal.book(
            BookingRequest(
                "reservation",
                datetime.combine(friday, time(8, 0), IST),
                2,
                "A",
                None,
                "",
                "",
                None,
                "k2",
            )
        )


async def test_a_starter_booking_runs_through_the_real_call_logic() -> None:
    config = restaurant()
    booking = starter_scenarios(config)[0]
    say = lambda t: LLMResponse(text=t, stop_reason=StopReason.END, usage=Usage(3, 2))  # noqa: E731
    llm = ScriptedLLMProvider([say(f"Lovely, step {i}.") for i in range(20)])
    result = await run_scenario(
        config,
        llm,
        name=booking.name,
        caller_lines=booking.caller_lines,
        expect=booking.expect,
        identity=SessionIdentity(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "Desk", "t-1"),
    )
    failed = [c for c in result.checks if not c["passed"]]
    assert result.passed, (failed, result.transcript.lines)
    assert ("create_reservation", "ok") in result.transcript.tools
    assert result.transcript.outcome == "task_completed"
    assert result.input_tokens == 0  # every step was plain: code asked, nobody waited
    data = result.as_json(None)
    assert data["lines"][0]["role"] == "agent" and data["lines"][1]["role"] == "caller"
