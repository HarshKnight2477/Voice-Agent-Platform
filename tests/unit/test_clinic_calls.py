"""Whole calls to the demo clinic, with the parts that code decides: who, when, whether it's
free, cancelling, moving, emergencies. The model only fills the gaps, so it's a stub here."""

from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from voice_platform.agent_tests.runner import SandboxCalendar, SandboxOutbox
from voice_platform.demo import clinic
from voice_platform.integrations.diary import CalendarSettings
from voice_platform.integrations.ports import BookingRequest, SlotQuery
from voice_platform.runtime.llm import LLMResponse, StopReason, Usage
from voice_platform.runtime.session import CallSession, SessionIdentity
from voice_platform.tools.catalog import PLATFORM_TOOLS
from voice_platform.tools.gateway import ToolGateway
from voice_platform.tools.registry import ToolRegistry

IST = ZoneInfo("Asia/Kolkata")
# Wednesday 23 December 2026, 9:57 in the morning. Friday is Christmas; Sunday is closed.
NOW = datetime(2026, 12, 23, 9, 57, tzinfo=IST)


class Model:
    """Says "Okay." and remembers what it was told."""

    def __init__(self) -> None:
        self.calls = 0
        self.notes = ""

    async def complete(self, request: Any) -> LLMResponse:
        self.calls += 1
        self.notes = request.system[-1].text
        return LLMResponse(text="Okay.", stop_reason=StopReason.END, usage=Usage(1, 1))


class NoAudit:
    async def record(self, record: Any) -> None:
        return None


class Call:
    def __init__(self) -> None:
        self.model = Model()
        self.calendar = SandboxCalendar(
            clinic.config(),
            CalendarSettings.from_dict(clinic.calendar(NOW.date())),
            clock=lambda: NOW,
        )
        registry = ToolRegistry(PLATFORM_TOOLS)
        self.session = CallSession(
            SessionIdentity(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "Clinic", "call-1"),
            clinic.config(),
            self.model,  # type: ignore[arg-type]
            registry,
            ToolGateway(registry, NoAudit()),  # type: ignore[arg-type]
            services={"scheduling": self.calendar, "message_sink": SandboxOutbox()},
            clock=lambda: NOW,
        )
        self.session.greeting()

    async def say(self, *lines: str) -> str:
        reply = ""
        for line in lines:
            reply = (await self.session.handle_user_turn(line)).say
        return reply

    @property
    def slots(self) -> dict[str, str]:
        return self.session.state.slots

    @property
    def booked(self) -> list[tuple[str, str, str]]:
        return [
            (b.customer_name, b.staff, b.starts_at.strftime("%a %d %H:%M"))
            for b in self.calendar.booked.values()
        ]

    async def book(self, name: str, phone: str, day: int, hour: int, staff: str) -> None:
        at = datetime(2026, 12, day, hour, tzinfo=IST)
        await self.calendar.book(
            BookingRequest("appointment", at, 1, name, phone, "", "", None, name + str(day), staff)
        )


async def test_a_visit_is_booked_with_the_doctor_who_fits_the_problem() -> None:
    c = Call()
    asked = await c.say("Hi, I'd like to book an appointment")
    assert asked == "Of course. What's the visit for, or which doctor would you like to see?"
    asked = await c.say("I've had a rash on my arm since Monday")
    assert c.slots["doctor"] == "Dr. Mehta"
    assert "date" not in c.slots  # "since Monday" is not when they want to come
    assert asked == (
        "Dr. Mehta, our skin specialist, can see you about that. What day would you like?"
    )
    offer = await c.say("Tomorrow")  # she isn't in on Thursdays, and Friday is Christmas
    assert offer.startswith("Sorry, Dr. Mehta isn't in on Thursday 24 December.")
    assert "Monday 28 December at 10 am" in offer
    await c.say("The first one is fine")
    assert (c.slots["date"], c.slots["time"]) == ("2026-12-28", "10:00")
    await c.say("Priya Sharma")
    readback = await c.say("98111 22233")
    assert readback == (
        "Just to confirm: an appointment with Dr. Mehta on Monday 28 December at 10 am, under "
        "the name Priya Sharma, phone 98111 22233. Is that right?"
    )
    assert c.booked == []
    done = await c.say("Yes, that's right")
    assert done.startswith("You're all booked in. Your reference is T 0 0, 0 1.")
    assert c.booked == [("Priya Sharma", "Dr. Mehta", "Mon 28 10:00")]


async def test_the_call_that_went_wrong_now_goes_right() -> None:
    """The first real test call: no trigger word, a closed day, "when are you free then?"."""
    c = Call()
    reply = await c.say("I have some trouble in my teeth")
    assert c.slots["doctor"] == "Dr. Kapoor"
    reply = await c.say("When is the doctor available?")
    assert reply == (
        "Dr. Kapoor can see you Thursday 24 December at 9 am or Saturday 26 December at 10 am. "
        "Which would suit you better?"
    )
    reply = await c.say("What about the 25th of December?")
    assert reply.startswith("Sorry, we're closed on Friday 25 December for Christmas.")
    assert "Saturday 26 December at 10 am" in reply


@pytest.mark.parametrize(
    "said,doctor",
    [
        ("I want to see Doctor Rao", "Dr. Rao"),
        ("an appointment with Doctor Raw please", "Dr. Rao"),  # as speech-to-text hears it
        ("I need an appointment, my son is coughing", "Dr. Fernandes"),
        ("I need to book a visit for my three year old", "Dr. Fernandes"),
        ("I'd like an appointment, I have a toothache", "Dr. Kapoor"),
    ],
)
async def test_the_right_doctor(said: str, doctor: str) -> None:
    c = Call()
    await c.say(said)
    assert c.slots["doctor"] == doctor


async def test_a_problem_nobody_lists_and_no_preference() -> None:
    c = Call()
    await c.say("Can I book an appointment?", "My knee clicks when I walk")
    assert c.slots["doctor"] == "Dr. Rao"
    c = Call()
    await c.say("Can I book an appointment?", "I don't mind, anyone")
    assert c.slots["doctor"] == "any"
    reply = await c.say("tomorrow morning")
    assert reply == (
        "I have 9 am or 10:30 am free on Thursday 24 December. Which would suit you better?"
    )


async def test_sundays_evenings_and_taken_times() -> None:
    c = Call()
    reply = await c.say("I'd like to see Doctor Rao on Sunday")
    assert reply.startswith("Sorry, we're closed on Sundays.") and "Monday 28 December" in reply
    c = Call()
    reply = await c.say("I'd like to see Doctor Rao tomorrow at eight in the evening")
    assert reply == (
        "Sorry, 8 pm isn't free. I can do 7:30 pm or 7 pm. Which would suit you better?"
    )
    assert "time" not in c.slots
    await c.say("seven thirty")
    assert c.slots["time"] == "19:30"
    c = Call()
    await c.book("Raj", "9000000001", 24, 10, "Dr. Rao")
    reply = await c.say("I'd like to see Doctor Rao tomorrow at 10 am")
    assert reply.startswith("Sorry, 10 am isn't free. I can do")
    c = Call()  # the same time with anyone goes to another doctor who is in
    await c.book("Raj", "9000000001", 24, 10, "Dr. Rao")
    await c.say("Any doctor please, I'd like to book an appointment tomorrow at 10 am")
    await c.say("Any doctor")
    assert c.slots["time"] == "10:00"
    reply = await c.say("Amit Shah", "9811122244")
    assert "with Dr. Kapoor on Thursday 24 December at 10 am" in reply


async def test_a_full_day_says_so_and_a_past_or_far_date_too() -> None:
    c = Call()
    for hour in (10, 11, 12):
        for minute in (0, 30):
            at = datetime(2026, 12, 28, hour, minute, tzinfo=IST)
            await c.calendar.book(
                BookingRequest("appointment", at, 1, "X", None, "", "", None, str(at), "Dr. Mehta")
            )
    reply = await c.say("An appointment with Doctor Mehta on Monday")
    assert reply.startswith("Sorry, Dr. Mehta has nothing left on Monday 28.")
    assert "Wednesday 30 December at 10 am" in reply
    c = Call()
    reply = await c.say("An appointment with Doctor Rao on the 20th of March")
    assert "bookings open 60 days ahead" in reply


async def test_cancelling_with_only_a_name_and_phone_number() -> None:
    c = Call()
    await c.book("Priya Sharma", "+91 98111 22233", 28, 10, "Dr. Mehta")
    asked = await c.say("I need to cancel my appointment")
    assert asked == "Of course. What name is the appointment under?"
    reply = await c.say("Priya Sharma", "098111 22233")
    assert reply == (
        "Just to confirm: cancel the appointment with Dr. Mehta on Monday 28 December at 10 am. "
        "Is that right?"
    )
    assert len(c.booked) == 1
    # "cancel it" is a yes here, not "drop it".
    assert (await c.say("Yes, cancel it")).startswith("Your appointment is cancelled.")
    assert c.booked == []


async def test_a_wrong_number_never_shows_whose_booking_it_is() -> None:
    c = Call()
    await c.book("Priya Sharma", "9811122233", 28, 10, "Dr. Mehta")
    reply = await c.say("Cancel my appointment please", "Priya Sharma", "9811100000")
    assert reply.startswith("I can't find a booking for Priya Sharma with that phone number.")
    assert "Mehta" not in reply
    reply = await c.say("Priya Sharma", "9811100000")
    assert "take a message" in reply and "Mehta" not in reply
    assert len(c.booked) == 1


async def test_moving_keeps_the_doctor_and_picks_between_two_visits() -> None:
    c = Call()
    await c.book("Priya Sharma", "9811122233", 24, 10, "Dr. Rao")
    await c.book("Priya Sharma", "9811122233", 28, 11, "Dr. Mehta")
    reply = await c.say("I want to reschedule my appointment", "Priya Sharma", "9811122233")
    assert reply.startswith("I can see two:")
    reply = await c.say("The one with Doctor Mehta")
    assert reply.startswith("I've found the appointment with Dr. Mehta on Monday 28 December")
    await c.say("Wednesday the 30th of December")
    reply = await c.say("ten in the morning")
    assert reply.endswith("to Wednesday 30 December at 10 am. Is that right?")
    assert (await c.say("yes please")).startswith("Your appointment has been moved.")
    assert ("Priya Sharma", "Dr. Mehta", "Wed 30 10:00") in c.booked


async def test_from_monday_to_wednesday_means_wednesday() -> None:
    c = Call()
    await c.book("Priya Sharma", "9811122233", 28, 11, "Dr. Rao")
    reply = await c.say(
        "Can I move my appointment from Monday to Wednesday?", "Priya Sharma", "9811122233"
    )
    assert c.slots["date"] in ("2026-12-23", "2026-12-30")
    assert "Dr. Rao has" in reply


async def test_changing_your_mind() -> None:
    c = Call()
    await c.book("Priya Sharma", "9811122233", 28, 10, "Dr. Mehta")
    await c.say("I'd like to book an appointment with Doctor Rao tomorrow at 10 am")
    reply = await c.say("Actually, never mind")
    assert "left everything as it is" in reply
    await c.say("I want to cancel my appointment instead")
    assert c.session.state.workflow_key == "cancel_visit"
    c = Call()
    await c.say("I'd like to see Doctor Rao tomorrow at 10 am", "Priya Sharma", "9811122233")
    reply = await c.say("Actually make it 11 am")
    assert "at 11 am" in reply and reply.endswith("Is that right?")
    assert "left everything" in await c.say("No, cancel that")
    assert c.booked == []


async def test_a_second_booking_for_the_family() -> None:
    c = Call()
    await c.say("I'd like to see Doctor Rao tomorrow at 10 am", "Priya Sharma", "9811122233", "Yes")
    await c.say("I'd also like to book an appointment for my son")
    assert c.slots.get("doctor") == "Dr. Fernandes"
    assert "customer_name" not in c.slots
    await c.say("tomorrow at 5 pm")
    reply = await c.say("It's for my son Aarav Sharma")
    assert "Dr. Fernandes on Thursday 24 December at 5 pm" in reply
    assert "Aarav Sharma, phone 98111 22233" in reply  # the number is already known
    await c.say("Yes")
    assert len(c.booked) == 2


@pytest.mark.parametrize(
    "said",
    [
        "My father has chest pain",
        "she can't breathe",
        "He is unconscious, he won't wake up",
        "there's blood everywhere, it's not stopping",
        "I took too many pills",
    ],
)
async def test_an_emergency_is_answered_at_once_without_the_model(said: str) -> None:
    c = Call()
    reply = await c.say(said)
    assert "hang up and call 1 1 2" in reply
    assert c.model.calls == 0


async def test_what_is_not_an_emergency_or_a_booking() -> None:
    c = Call()
    for said in (
        "How much is an appointment?",
        "Do you take insurance?",
        "I have a cough but no chest pain",
    ):
        assert "1 1 2" not in await c.say(said)
    c = Call()
    await c.say("How much does a consultation cost?")
    assert c.session.state.workflow_key is None


async def test_the_agent_knows_the_doctors_and_the_holidays() -> None:
    c = Call()
    facts = c.calendar.diary.facts()
    assert "- Dr. Mehta, Skin specialist: Monday 10 am to 1 pm; Wednesday 10 am" in facts
    assert "Friday 25 December (Christmas)" in facts


async def test_the_sample_diary_can_really_be_booked_and_leaves_room() -> None:
    c = Call()
    sample = [b for b in clinic.bookings(NOW.date()) if b.starts_at > NOW + timedelta(hours=1)]
    for b in sample:
        await c.calendar.book(b)
    assert len(sample) > 40
    for person in clinic.STAFF:
        free = await c.calendar.next_free(
            SlotQuery("appointment", NOW.date(), time(10), staff=person["name"])
        )
        assert len(free) == 2


async def test_keeping_a_visit_after_asking_to_cancel_it() -> None:
    c = Call()
    await c.book("Priya Sharma", "9811122233", 28, 10, "Dr. Mehta")
    await c.say("Cancel my appointment please", "Priya Sharma", "9811122233")
    assert "left everything as it is" in await c.say("Actually no, don't cancel it")
    assert len(c.booked) == 1


async def test_a_new_day_or_when_then_while_choosing_a_time() -> None:
    c = Call()
    reply = await c.say("I have some trouble in my teeth", "tomorrow evening")
    assert "Thursday 24 December" in reply
    reply = await c.say("What about the 25th?")
    assert reply.startswith("Sorry, we're closed on Friday 25 December for Christmas.")
    assert "Saturday 26 December" in reply
    reply = await c.say("So when is the doctor available?")
    assert reply.startswith("Dr. Kapoor can see you Thursday 24 December")


async def test_a_doctors_name_and_a_day_are_enough_to_start() -> None:
    c = Call()
    await c.book("Rahul Verma", "9800000001", 24, 10, "Dr. Rao")
    reply = await c.say("I need Doctor Rao tomorrow at 10 am")
    assert reply.startswith("Sorry, 10 am isn't free.")
    assert await c.say("ten thirty") == ("Thank you. What's the patient's full name?")


async def test_a_closed_day_is_said_before_asking_who() -> None:
    c = Call()
    reply = await c.say("Can I come in on Sunday to see a doctor?")
    assert reply.startswith("Sorry, we're closed on Sundays. What's the visit for")
    assert "Dr. Rao can see you Monday 28 December" in await c.say("Doctor Rao")


@pytest.mark.parametrize(
    "asked", ["Am I talking to a real person?", "Are you a robot?", "Is this a recording?"]
)
async def test_it_never_claims_to_be_a_person(asked: str) -> None:
    c = Call()
    reply = await c.say(asked)
    assert reply.startswith("I'm an AI assistant for Sunrise Family Clinic, not a person.")
    assert c.model.calls == 0


async def test_asking_for_a_person_is_not_asking_if_it_is_one() -> None:
    c = Call()
    await c.say("Can I talk to a real person?")
    assert c.model.calls == 1


@pytest.mark.parametrize(
    ("heard", "doctor"),
    [
        ("Dr. Maida", "Dr. Mehta"), ("Dr. Maiden", "Dr. Mehta"), ("Doctor Mata", "Dr. Mehta"),
        ("Dr. Kepor", "Dr. Kapoor"), ("Dr. Raw", "Dr. Rao"), ("Dr. Fernandez", "Dr. Fernandes"),
    ],
)  # fmt: skip
async def test_names_as_speech_to_text_writes_them(heard: str, doctor: str) -> None:
    c = Call()
    await c.say(f"I'd like to see {heard}")
    assert c.slots["doctor"] == doctor


async def test_an_unknown_doctor_is_not_guessed() -> None:
    c = Call()
    await c.say("I'd like to see Dr. Krishnan")
    assert "doctor" not in c.slots


async def test_a_number_with_digits_missing_is_asked_for_again() -> None:
    c = Call()
    await c.say("I'd like to see Doctor Rao tomorrow at 11 am")
    assert await c.say("Yes please") != "Thank you. And what's the best phone number for you?"
    assert "customer_name" not in c.slots  # "Yes please" is nobody's name
    await c.say("Aanya Nair")
    assert (await c.say("9855, 66677")).startswith("Sorry, I didn't get all of that number.")
    assert "phone 98555 66677" in await c.say("98555 66677")


async def test_a_foreign_number_is_taken_in_the_end() -> None:
    c = Call()
    await c.say("I'd like to see Doctor Rao tomorrow at 11 am", "Aanya Nair")
    reply = await c.say("5550 1234", "5550 1234", "5550 1234")
    assert reply.startswith("Just to confirm")


async def test_a_misheard_doctor_is_put_right_for_the_model_too() -> None:
    c = Call()
    await c.say("How much does it cost to see Dr. Maida?")
    assert c.session.history[0].text == "How much does it cost to see Dr. Mehta?"


async def test_asking_again_is_plain_and_needs_no_model() -> None:
    c = Call()
    reply = await c.say("I'd like to see Doctor Rao tomorrow at 11 am", "Yes")
    assert reply == "Sorry, I didn't catch that. What's the patient's full name?"
    assert (await c.say("hold on")).startswith("Take your time.")
    assert c.model.calls == 0


async def test_a_number_with_words_that_sound_like_digits() -> None:
    c = Call()
    await c.say("I'd like to see Doctor Rao tomorrow at 11 am", "Aanya Nair")
    assert "phone 98201 45637" in await c.say("My number is 98201 for 5637.")
    assert "booked in" in await c.say("Yes")
    assert await c.say("No thank you, bye.") == "You're welcome. Thanks for calling, and goodbye!"
    assert c.model.calls == 0


async def test_thanks_in_the_middle_is_not_goodbye() -> None:
    c = Call()
    reply = await c.say("I'd like to see Doctor Rao tomorrow at 11 am", "Okay, thank you")
    assert "What's the patient's full name?" in reply
