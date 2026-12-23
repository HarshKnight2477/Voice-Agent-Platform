"""The built-in booking calendar and the booking tools."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.integrations.native_calendar import CalendarSettings, NativeCalendar
from voice_platform.integrations.ports import BookingRequest, IntegrationError, SlotQuery
from voice_platform.tools.scheduling import spoken_when

pytestmark = pytest.mark.integration

IST = ZoneInfo("Asia/Kolkata")
# "Now" for every test: Monday 30 Nov 2026, 10:00 in India.
NOW = datetime(2026, 11, 30, 10, 0, tzinfo=IST)
TUESDAY = NOW.date() + timedelta(days=1)


def config() -> AgentConfig:
    return AgentConfig.model_validate(
        {
            "business": {
                "name": "Sunrise Cafe",
                "timezone": "Asia/Kolkata",
                "hours": {
                    d: [{"open": "12:00", "close": "15:00"}, {"open": "19:00", "close": "22:00"}]
                    for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
                },
            }
        }
    )


async def new_org(owner_engine: AsyncEngine) -> uuid.UUID:
    org = uuid.uuid4()
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO organizations (id, name, slug) VALUES (:id, :n, :s)"),
            {"id": org, "n": "Cafe", "s": f"cafe-{org.hex[:8]}"},
        )
    return org


def calendar(
    sm: async_sessionmaker[AsyncSession], org: uuid.UUID, **settings: int
) -> NativeCalendar:
    return NativeCalendar(
        sm, org, config(), CalendarSettings(**settings), clock=lambda: NOW.astimezone(UTC)
    )


def request(at: time, party: int = 2, name: str = "Raj", key: str | None = None) -> BookingRequest:
    return BookingRequest(
        kind="reservation",
        starts_at=datetime.combine(TUESDAY, at, IST),
        party_size=party,
        customer_name=name,
        customer_phone="+919811122233",
        service="",
        notes="",
        call_id="call-1",
        idempotency_key=key or uuid.uuid4().hex,
    )


async def test_free_slots_follow_opening_hours_and_notice(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    cal = calendar(app_sessions, await new_org(owner_engine))
    slots = await cal.find_slots(
        SlotQuery("reservation", TUESDAY, time(19, 30), party_size=4), limit=20
    )
    starts = [s.starts_at.astimezone(IST).time() for s in slots]
    assert starts[0] == time(19, 30)  # nearest to what the caller asked for first
    assert time(20, 30) in starts and time(21, 0) not in starts  # 90 min must fit before 22:00
    assert time(16, 0) not in starts  # closed between shifts
    # Today: nothing earlier than an hour from now (min notice 60 min at 10:00).
    today = await cal.find_slots(SlotQuery("reservation", NOW.date()), limit=50)
    assert all(s.starts_at >= NOW + timedelta(minutes=60) for s in today)
    with pytest.raises(IntegrationError) as past:
        await cal.find_slots(SlotQuery("reservation", NOW.date() - timedelta(days=1)))
    assert past.value.kind == "invalid"
    with pytest.raises(IntegrationError, match="up to 10"):
        await cal.find_slots(SlotQuery("reservation", TUESDAY, party_size=12))


async def test_booking_is_idempotent_and_capacity_is_respected(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    cal = calendar(app_sessions, await new_org(owner_engine), seats_per_slot=6)
    first = await cal.book(request(time(19, 0), party=4, key="k1"))
    again = await cal.book(request(time(19, 0), party=4, key="k1"))  # a retry
    assert again.reference == first.reference
    assert len(first.reference) == 6 and first.reference.isalnum()
    with pytest.raises(IntegrationError) as full:
        await cal.book(request(time(19, 30), party=4))  # overlaps 19:00-20:30, 8 > 6 seats
    assert full.value.kind == "conflict"
    ok = await cal.book(request(time(19, 30), party=2))  # 6 seats exactly
    assert ok.party_size == 2
    slots = await cal.find_slots(
        SlotQuery("reservation", TUESDAY, time(19, 0), party_size=1), limit=50
    )
    assert time(19, 0) not in [s.starts_at.astimezone(IST).time() for s in slots]
    with pytest.raises(IntegrationError, match="isn't one we take"):
        await cal.book(request(time(19, 10)))  # not on the 30-minute grid


async def test_two_callers_cannot_take_the_last_table(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    cal = calendar(app_sessions, await new_org(owner_engine), seats_per_slot=4)
    results = await asyncio.gather(
        cal.book(request(time(13, 0), party=4, name="A")),
        cal.book(request(time(13, 0), party=4, name="B")),
        return_exceptions=True,
    )
    assert sum(1 for r in results if isinstance(r, IntegrationError) and r.kind == "conflict") == 1
    assert sum(1 for r in results if not isinstance(r, Exception)) == 1


async def test_cancel_and_reschedule_need_reference_and_name(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    cal = calendar(app_sessions, await new_org(owner_engine))
    b = await cal.book(request(time(12, 0), name="Priya Shah"))
    with pytest.raises(IntegrationError) as wrong:
        await cal.cancel(b.reference, "Someone Else")
    assert wrong.value.kind == "not_found"
    moved = await cal.reschedule(
        b.reference.lower(), "priya shah", datetime.combine(TUESDAY, time(20, 0), IST)
    )
    assert moved.starts_at.astimezone(IST).time() == time(20, 0)
    cancelled = await cal.cancel(b.reference, "Priya Shah")
    assert cancelled.reference == b.reference
    with pytest.raises(IntegrationError):
        await cal.cancel(b.reference, "Priya Shah")  # already cancelled


async def test_bookings_are_private_to_each_business(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    a = calendar(app_sessions, await new_org(owner_engine))
    b = calendar(app_sessions, await new_org(owner_engine))
    booking = await a.book(request(time(12, 30), name="Raj"))
    with pytest.raises(IntegrationError):
        await b.cancel(booking.reference, "Raj")  # another business can't find it
    # And another business's bookings don't use up this one's seats.
    slots = await b.find_slots(SlotQuery("reservation", TUESDAY, time(12, 30)), limit=1)
    assert slots[0].starts_at.astimezone(IST).time() == time(12, 30)


def test_spoken_dates_and_times() -> None:
    assert spoken_when("2026-12-01", "19:30") == "Tuesday 1 December at 7:30 pm"
    assert spoken_when("2026-12-05", "12:00") == "Saturday 5 December at 12 pm"


async def test_restaurant_flow_books_the_built_in_calendar(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    """Template reservation flow end to end: spoken answers -> exact readback -> yes ->
    booking in the calendar; a full time is caught as soon as it's said."""
    from voice_platform.agents.templates import TEMPLATES
    from voice_platform.providers.llm.scripted import ScriptedLLMProvider
    from voice_platform.runtime.llm import LLMResponse, StopReason, Usage
    from voice_platform.runtime.session import CallSession, SessionIdentity
    from voice_platform.tools.catalog import PLATFORM_TOOLS
    from voice_platform.tools.gateway import ToolGateway
    from voice_platform.tools.registry import ToolRegistry

    org = await new_org(owner_engine)
    base = TEMPLATES["restaurant_receptionist"].build_config("Sunrise Cafe", "Asia/Kolkata")
    cfg = AgentConfig.model_validate(
        {**base.model_dump(mode="json"), "business": config().business.model_dump(mode="json")}
    )
    cal = calendar(app_sessions, org, seats_per_slot=4)
    await cal.book(request(time(19, 0), party=4, name="Earlier Guest"))  # 19:00-20:30 is full
    say = lambda t: LLMResponse(text=t, stop_reason=StopReason.END, usage=Usage(1, 1))  # noqa: E731
    registry = ToolRegistry(PLATFORM_TOOLS)
    s = CallSession(
        SessionIdentity(org, uuid.uuid4(), uuid.uuid4(), "Desk", f"call-{uuid.uuid4().hex[:6]}"),
        cfg,
        ScriptedLLMProvider([say(f"q{i}") for i in range(12)]),
        registry,
        ToolGateway(registry),
        services={"scheduling": cal},
        clock=lambda: NOW.astimezone(UTC),
    )
    s.greeting()
    await s.handle_user_turn("I'd like to book a table")
    assert s.state.workflow_key == "reservation" and s.state.workflow_awaiting == "date"
    await s.handle_user_turn("tomorrow")
    assert s.state.slots["date"] == TUESDAY.isoformat()
    r = await s.handle_user_turn("half past seven")
    # 19:30 overlaps the full 19:00 booking: checked in code at once, other times offered.
    assert r.say.startswith("Sorry, 7:30 pm isn't free. I can do")
    assert s.state.workflow_status == "collecting" and "time" not in s.state.slots
    await s.handle_user_turn("four of us")
    assert s.state.slots["party_size"] == "4"
    await s.handle_user_turn("8:30 pm then")
    r = await s.handle_user_turn("my name is Raj")
    assert r.say.startswith("Just to confirm: a table for 4 on Tuesday 1 December at 8:30 pm")
    r = await s.handle_user_turn("yes please")
    assert s.state.workflow_status == "done"
    async with owner_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT customer_name, party_size, starts_at FROM bookings "
                    "WHERE organization_id = :o AND customer_name = 'Raj'"
                ),
                {"o": org},
            )
        ).one()
    assert row.party_size == 4 and row.starts_at.astimezone(IST).time() == time(20, 30)


# ---------------------------------------------------------------- a clinic's diary


def clinic_calendar(sm: async_sessionmaker[AsyncSession], org: uuid.UUID) -> NativeCalendar:
    from voice_platform.demo import clinic

    return NativeCalendar(
        sm,
        org,
        clinic.config(),
        CalendarSettings.from_dict(clinic.calendar(NOW.date())),
        clock=lambda: NOW.astimezone(UTC),
    )


def visit(day: int, hour: int, staff: str, name: str = "Priya Sharma") -> BookingRequest:
    at = datetime(2026, 12, day, hour, tzinfo=IST)
    return BookingRequest(
        "appointment", at, 1, name, "+91 98111 22233", "", "", None, uuid.uuid4().hex, staff
    )


async def test_each_doctor_has_their_own_diary(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    cal = clinic_calendar(app_sessions, await new_org(owner_engine))
    first = await cal.book(visit(2, 11, "Dr. Rao"))
    assert first.staff == "Dr. Rao"
    with pytest.raises(IntegrationError) as taken:
        await cal.book(visit(2, 11, "Dr. Rao", "Raj Kumar"))
    assert taken.value.kind == "conflict"
    assert (await cal.book(visit(2, 11, "Dr. Mehta", "Raj Kumar"))).staff == "Dr. Mehta"
    # Tuesday isn't Dr. Mehta's day: the next free time is Wednesday, past the one just taken.
    query = SlotQuery("appointment", datetime(2026, 12, 1).date(), None, staff="Dr. Mehta")
    assert await cal.find_slots(query) == []
    free = await cal.next_free(query)
    assert free[0].starts_at.astimezone(IST).date().day == 2 and free[0].staff == "Dr. Mehta"


async def test_a_visit_is_found_by_name_and_phone_and_keeps_its_doctor(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    cal = clinic_calendar(app_sessions, await new_org(owner_engine))
    booked = await cal.book(visit(2, 11, "Dr. Mehta"))
    assert await cal.find_bookings("Priya Sharma", "9000000000") == []
    assert await cal.find_bookings("Raj Kumar", "9811122233") == []
    [found] = await cal.find_bookings("priya", "098111 22233")
    assert found.reference == booked.reference
    moved = await cal.reschedule(
        found.reference, "Priya Sharma", datetime(2026, 12, 4, 11, tzinfo=IST)
    )
    assert moved.staff == "Dr. Mehta"
    other = clinic_calendar(app_sessions, await new_org(owner_engine))
    assert await other.find_bookings("Priya Sharma", "9811122233") == []  # another business
