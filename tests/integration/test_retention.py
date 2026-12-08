"""Old call data is deleted when the business says so, and only then, and only its own."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from api_harness import Harness, csrf, make_harness, signup
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_outbound_and_recordings import FakeTelephony, _setup, number

from voice_platform.calls.recorder import CallRecorder
from voice_platform.calls.retention import delete_old_data
from voice_platform.infrastructure.database import tenant_transaction

pytestmark = pytest.mark.integration

PER_CALL = ("call_messages", "call_events", "tool_executions", "caller_messages", "call_recordings")


@pytest.fixture
async def h(
    app_sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> AsyncIterator[Harness]:
    async for harness in make_harness(
        app_sessions, telephony=FakeTelephony(), recordings_dir=str(tmp_path)
    ):
        yield harness


async def _org(h: Harness) -> uuid.UUID:
    return uuid.UUID((await h.client.get("/api/v1/organizations/current")).json()["id"])


async def _call(h: Harness, n: dict[str, object], headers: dict[str, str], tmp: Path) -> uuid.UUID:
    """A finished outgoing call with a bit of everything, made today."""
    org_id = await _org(h)
    r = await h.client.post(
        "/api/v1/calls/outbound",
        json={"phone_number_id": n["id"], "to": number(), "consent_confirmed": True},
        headers=headers,
    )
    assert r.status_code == 202, r.text
    call_id = uuid.UUID(r.json()["call_id"])
    recorder = CallRecorder(h.sessions, org_id, call_id)
    recorder.mark_started()
    recorder.event("greeting")
    key = f"{org_id}/{call_id}.ogg"
    recorder.recording_started("EG_test", key)
    recorder.end(status="completed", end_reason="caller_hung_up")
    assert await recorder.close()
    (tmp / str(org_id)).mkdir(exist_ok=True)
    (tmp / key).write_bytes(b"audio")
    values = {"o": org_id, "c": call_id, "k": uuid.uuid4().hex}
    async with tenant_transaction(h.sessions, org_id=org_id, user_id=None) as s:
        for statement in (
            "INSERT INTO call_messages (organization_id, call_id, seq, role, text) "
            "VALUES (:o, :c, 999, 'caller', 'my secret')",
            "INSERT INTO caller_messages (organization_id, call_id, caller_name, callback_number,"
            " message, idempotency_key) VALUES (:o, :c, 'Priya', '+919812345678', 'Call me', :k)",
            "INSERT INTO tool_executions (organization_id, call_id, agent_version_id, tool,"
            " outcome, latency_ms, attempts, idempotency_key, at) "
            "VALUES (:o, :c, :c, 'get_hours', 'ok', 1, 1, :k, now())",
        ):
            names = {k: v for k, v in values.items() if f":{k}" in statement}
            await s.execute(text(statement), names)
    return call_id


async def _age(h: Harness, org_id: uuid.UUID, call_id: uuid.UUID, days: float) -> None:
    async with tenant_transaction(h.sessions, org_id=org_id, user_id=None) as s:
        await s.execute(
            text("UPDATE calls SET created_at = :t, started_at = :t, ended_at = :t WHERE id = :c"),
            {"t": datetime.now(UTC) - timedelta(days=days), "c": call_id},
        )


async def _rows(h: Harness, org_id: uuid.UUID, call_id: uuid.UUID) -> dict[str, int]:
    async with tenant_transaction(h.sessions, org_id=org_id, user_id=None) as s:
        return {
            t: await s.scalar(text(f"SELECT count(*) FROM {t} WHERE call_id = :c"), {"c": call_id})  # noqa: S608
            or 0
            for t in PER_CALL
        }


async def test_old_calls_lose_what_was_said_but_still_count(h: Harness, tmp_path: Path) -> None:
    headers, n, _ = await _setup(h)
    org_id = await _org(h)
    old, recent = [await _call(h, n, headers, tmp_path) for _ in range(2)]
    await _age(h, org_id, old, 91)
    await _age(h, org_id, recent, 89)
    async with tenant_transaction(h.sessions, org_id=org_id, user_id=None) as s:
        for key, days in (("old", 100), ("new", 10), ("next", -10)):
            await s.execute(
                text(
                    "INSERT INTO bookings (organization_id, reference, starts_at, ends_at,"
                    " customer_name, idempotency_key)"
                    " VALUES (:o, :k, :t, CAST(:t AS timestamptz) + interval '1 hour', 'Priya', :k)"
                ),
                {"o": org_id, "k": key, "t": datetime.now(UTC) - timedelta(days=days)},
            )

    await delete_old_data(h.sessions, str(tmp_path))

    assert set((await _rows(h, org_id, old)).values()) == {0}
    assert all((await _rows(h, org_id, recent)).values())
    assert not (tmp_path / f"{org_id}/{old}.ogg").exists()
    assert (tmp_path / f"{org_id}/{recent}.ogg").exists()
    async with tenant_transaction(h.sessions, org_id=org_id, user_id=None) as s:
        left = set(await s.scalars(text("SELECT reference FROM bookings")))
    assert left == {"new", "next"}

    call = (await h.client.get(f"/api/v1/calls/{old}")).json()
    assert call["status"] == "completed" and call["details_deleted_at"]
    assert call["to_number"] is None  # the person who was called
    assert call["from_number"] == n["e164"]  # the business's own number
    assert call["transcript"] == [] and call["timeline"] == []
    assert (await h.client.get(f"/api/v1/calls/{recent}")).json()["details_deleted_at"] is None


async def test_each_business_keeps_its_own_time_and_is_looked_at_once_a_day(
    h: Harness, tmp_path: Path
) -> None:
    headers, n, _ = await _setup(h)
    first = await _org(h)
    call = await _call(h, n, headers, tmp_path)
    await _age(h, first, call, 10)
    # Another business with a shorter time must not affect this one.
    other = csrf(await signup(h, org="Short Memory"))
    await h.client.patch(
        "/api/v1/organizations/current", json={"data_retention_days": 1}, headers=other
    )
    await delete_old_data(h.sessions, str(tmp_path))
    assert all((await _rows(h, first, call)).values())

    async with tenant_transaction(h.sessions, org_id=first, user_id=None) as s:
        await s.execute(text("UPDATE organizations SET data_retention_days = 7"))
    await delete_old_data(h.sessions, str(tmp_path))
    assert all((await _rows(h, first, call)).values())  # already looked today
    tomorrow = datetime.now(UTC) + timedelta(hours=25)
    await delete_old_data(h.sessions, str(tmp_path), now=tomorrow)
    assert set((await _rows(h, first, call)).values()) == {0}


async def test_a_call_still_going_is_left_alone(h: Harness, tmp_path: Path) -> None:
    headers, n, _ = await _setup(h)
    org_id = await _org(h)
    call = await _call(h, n, headers, tmp_path)
    await _age(h, org_id, call, 100)
    async with tenant_transaction(h.sessions, org_id=org_id, user_id=None) as s:
        await s.execute(text("UPDATE calls SET status = 'in_progress', ended_at = NULL"))
    await delete_old_data(h.sessions, str(tmp_path))
    assert all((await _rows(h, org_id, call)).values())


async def test_every_business_is_on_the_list(h: Harness, owner_engine: AsyncEngine) -> None:
    await signup(h)
    async with owner_engine.connect() as conn:
        missing = await conn.scalar(
            text(
                "SELECT count(*) FROM organizations o WHERE NOT EXISTS "
                "(SELECT 1 FROM retention_checks r WHERE r.organization_id = o.id)"
            )
        )
    assert missing == 0
