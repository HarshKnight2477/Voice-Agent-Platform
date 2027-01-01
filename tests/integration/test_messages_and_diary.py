"""Messages callers left, alerts about calls, and bookings made on the dashboard."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, time, timedelta
from typing import Any

import pytest
from api_harness import Harness, csrf, make_harness, signup, unique_email
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_native_calendar import IST, TUESDAY, calendar, new_org
from test_telephony_api import FakeTelephony

from voice_platform.calls.alerts import CallAlerts
from voice_platform.calls.recorder import CallRecorder
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.ports import SlotQuery
from voice_platform.providers.telephony.livekit_provider import LiveKitProvider
from voice_platform.runtime.session import TurnResult
from voice_platform.shared.config import get_settings

pytestmark = pytest.mark.integration
OPERATOR = "boss@platform.example"


@pytest.fixture
async def h(app_sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[Harness]:
    class Telephony(FakeTelephony):
        def issue_web_join(self, **kwargs: Any) -> Any:
            return LiveKitProvider(get_settings()).issue_web_join(**kwargs)

    async for harness in make_harness(app_sessions, telephony=Telephony()):
        yield harness


async def _business(h: Harness) -> tuple[str, dict[str, str], uuid.UUID, CallRecorder]:
    """A business with one test call going on."""
    email = unique_email()
    resp = await signup(h, email)
    headers, org = csrf(resp), uuid.UUID(resp.json()["organization_id"])
    post = h.client.post
    agent = (await post("/api/v1/agents", json={"name": "Desk"}, headers=headers)).json()["id"]
    made = await post(f"/api/v1/agents/{agent}/versions", json={}, headers=headers)
    assert made.status_code == 201, made.text
    call = await post(f"/api/v1/agents/{agent}/test-calls", json={}, headers=headers)
    assert call.status_code == 201, call.text
    call_id = uuid.UUID(call.json()["call_id"])
    return email, headers, call_id, CallRecorder(h.sessions, org, call_id)


async def _leave_message(recorder: CallRecorder) -> None:
    await recorder.save(
        None,  # type: ignore[arg-type]
        {
            "caller_name": "Priya",
            "callback_number": "+919812345678",
            "message": "Please call me about my report.",
            "idempotency_key": uuid.uuid4().hex,
        },
    )


def _alerts(h: Harness) -> CallAlerts:
    return CallAlerts(h.sessions, h.mailer, "http://dashboard.test/", OPERATOR)


def _mails(h: Harness, to: str) -> list[tuple[str, str]]:
    return [(m.kind, m.link) for m in h.mailer.sent if m.to == to and m.kind.startswith("call")]


async def test_a_message_is_listed_counted_and_marked_done(h: Harness) -> None:
    _, headers, call_id, recorder = await _business(h)
    await _leave_message(recorder)
    get = h.client.get
    (m,) = (await get("/api/v1/messages")).json()["data"]
    assert (m["caller_name"], m["callback_number"]) == ("Priya", "+919812345678")
    assert m["call_id"] == str(call_id) and m["status"] == "new" and m["is_test"] is True
    assert (await get("/api/v1/messages/summary")).json() == {"new": 1, "email_works": False}

    done = await h.client.patch(
        f"/api/v1/messages/{m['id']}", json={"status": "done"}, headers=headers
    )
    assert done.status_code == 200 and done.json()["status"] == "done"
    assert (await get("/api/v1/messages/summary")).json()["new"] == 0
    assert (await get("/api/v1/messages?status=new")).json()["data"] == []
    assert len((await get("/api/v1/messages?status=done")).json()["data"]) == 1


async def test_the_owner_hears_at_once_and_only_once(h: Harness) -> None:
    email, _, call_id, recorder = await _business(h)
    await _leave_message(recorder)
    emergency = TurnResult(say="Call 112 now.", events=[{"type": "emergency_advice"}])
    recorder.record_turn("He can't breathe", emergency, turns=1, intent=None)
    recorder.event("transfer_failed", reason="no_answer")
    recorder.end(status="completed", end_reason="caller_hung_up")
    assert await recorder.close()

    alerts = _alerts(h)
    await alerts.send()
    page = f"http://dashboard.test/calls/{call_id}"
    assert sorted(_mails(h, email)) == [
        ("caller_emergency", page),
        ("caller_message", "http://dashboard.test/messages"),
        ("caller_transfer_failed", page),
    ]
    await alerts.send()
    assert len(_mails(h, email)) == 3
    assert _mails(h, OPERATOR) == []  # nothing was wrong with the platform


async def test_a_business_can_switch_the_emails_off(h: Harness) -> None:
    email, headers, _, recorder = await _business(h)
    off = await h.client.patch(
        "/api/v1/organizations/current", json={"alert_emails": False}, headers=headers
    )
    assert off.json()["alert_emails"] is False
    await _leave_message(recorder)
    await _alerts(h).send()
    assert _mails(h, email) == []


async def test_old_alerts_are_dropped(h: Harness, owner_engine: AsyncEngine) -> None:
    email, _, call_id, recorder = await _business(h)
    await _leave_message(recorder)
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("UPDATE call_alerts SET created_at = :t WHERE call_id = :c"),
            {"t": datetime.now(UTC) - timedelta(days=1), "c": call_id},
        )
    await _alerts(h).send()
    assert _mails(h, email) == []


@pytest.mark.parametrize(
    ("end_reason", "told"), [("agent_error", 1), ("not_answered_busy", 0), ("all_lines_busy", 0)]
)
async def test_the_operator_hears_about_broken_calls(
    h: Harness, end_reason: str, told: int
) -> None:
    email, _, _, recorder = await _business(h)
    recorder.end(status="failed", end_reason=end_reason)
    assert await recorder.close()
    alerts = _alerts(h)
    await alerts.send()
    assert len(_mails(h, OPERATOR)) == told
    assert _mails(h, email) == []


# ---------------------------------------------------------------- bookings by hand


def _when(at: str = "10:00", **more: object) -> dict[str, object]:
    return {"day": "2027-03-01", "at": at, "minutes": 30, "timezone": "Asia/Kolkata", **more}


async def _add(h: Harness, headers: dict[str, str], **body: object) -> Any:
    return await h.client.post("/api/v1/bookings", json=body, headers=headers)


async def test_the_front_desk_adds_and_moves_a_booking(h: Harness) -> None:
    headers = csrf(await signup(h))
    asha = {"kind": "appointment", "customer_name": "Asha", "staff": "Dr. Rao"}
    made = await _add(h, headers, **_when(), **asha)
    assert made.status_code == 201, made.text
    b = made.json()
    assert b["starts_at"] == "2027-03-01T04:30:00Z" and b["source"] == "dashboard"

    clash = await _add(h, headers, **_when("10:15"), **(asha | {"customer_name": "Ravi"}))
    assert clash.status_code == 409 and "already has Asha at 10:00" in clash.json()["title"]
    other = await _add(h, headers, **_when("10:15"), **(asha | {"staff": "Dr. Mehta"}))
    assert other.status_code == 201  # somebody else is free

    move = f"/api/v1/bookings/{b['id']}/move"
    to_taken = await h.client.post(move, json=_when("10:30", staff="Dr. Mehta"), headers=headers)
    assert to_taken.status_code == 409
    moved = await h.client.post(move, json=_when("10:10", staff="Dr. Rao"), headers=headers)
    assert moved.status_code == 200, moved.text  # overlapping only its own old time
    assert moved.json()["starts_at"] == "2027-03-01T04:40:00Z"

    nameless = await _add(h, headers, **_when("15:00"), kind="appointment")
    assert nameless.status_code == 422


async def test_bookings_stay_in_google_calendar_when_it_is_connected(h: Harness) -> None:
    resp = await signup(h)
    headers, org = csrf(resp), uuid.UUID(resp.json()["organization_id"])
    async with tenant_transaction(h.sessions, org_id=org, user_id=None) as s:
        await s.execute(
            text(
                "INSERT INTO integrations (organization_id, provider, display_name, status) "
                "VALUES (:o, 'google_calendar', 'Google', 'active')"
            ),
            {"o": org},
        )
    r = await _add(h, headers, **_when(), kind="block")
    assert r.status_code == 409 and r.json()["code"] == "uses_google_calendar"


async def test_the_agent_does_not_offer_blocked_time(
    owner_engine: AsyncEngine, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    org = await new_org(owner_engine)
    cal = calendar(app_sessions, org)
    query = SlotQuery(kind="reservation", day=TUESDAY, party_size=2, preferred_time=time(19, 0))
    assert (await cal.find_slots(query, limit=1))[0].starts_at.time() == time(19, 0)
    start = datetime.combine(TUESDAY, time(19, 0), IST)
    async with tenant_transaction(app_sessions, org_id=org, user_id=None) as s:
        await s.execute(
            text(
                "INSERT INTO bookings (organization_id, reference, kind, starts_at, ends_at,"
                " customer_name, source, idempotency_key)"
                " VALUES (:o, 'BLOCK1', 'appointment', :a, :b, 'Private party', 'block', 'k')"
            ),
            {"o": org, "a": start, "b": start + timedelta(hours=1)},
        )
    offered = [s.starts_at.time() for s in await cal.find_slots(query, limit=20)]
    assert time(19, 0) not in offered and time(19, 30) not in offered
    assert time(20, 0) in offered
