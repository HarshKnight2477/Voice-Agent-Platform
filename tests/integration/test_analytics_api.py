"""Call analytics: counts, success rate, response times and days in the business's time zone."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from api_harness import Harness, make_harness
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_calls_api import _verifier, agent_with_version

from voice_platform.calls.models import Call
from voice_platform.calls.service import LoadedCall, load_call
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.tenancy.models import Organization
from voice_platform.usage.limits import Limits

pytestmark = pytest.mark.integration


async def _business_with_calls(
    h: Harness, sm: async_sessionmaker[AsyncSession]
) -> tuple[LoadedCall, str]:
    headers, agent_id = await agent_with_version(h)
    body = (
        await h.client.post(f"/api/v1/agents/{agent_id}/test-calls", json={}, headers=headers)
    ).json()
    loaded = await load_call(
        sm,
        json.loads(_verifier().verify(body["token"]).room_config.agents[0].metadata),
        Limits(),
    )
    now = datetime.now(UTC)

    def call(ago: timedelta, outcome: str, seconds: int, response: float | None) -> Call:
        at = now - ago
        return Call(
            organization_id=loaded.organization_id,
            agent_id=loaded.agent_id,
            agent_version_id=loaded.agent_version_id,
            direction="inbound",
            channel="phone",
            status="transferred" if outcome == "transferred" else "completed",
            room_name=f"r-{at.timestamp()}",
            outcome=outcome,
            created_at=at,
            started_at=at,
            ended_at=at + timedelta(seconds=seconds),
            avg_response_ms=response,
            slowest_response_ms=response * 2 if response else None,
            cost_usd=Decimal("0.01"),
            cost_complete=True,
        )

    async with tenant_transaction(sm, org_id=loaded.organization_id, user_id=None) as s:
        await s.execute(
            update(Organization)
            .where(Organization.id == loaded.organization_id)
            .values(timezone="Asia/Kolkata")
        )
        s.add_all(
            [
                call(timedelta(minutes=1), "task_completed", 60, 800.0),
                call(timedelta(minutes=2), "transferred", 120, 1200.0),
                call(timedelta(days=1), "message_taken", 90, None),
                call(timedelta(days=10), "no_conversation", 5, None),
            ]
        )
    return loaded, agent_id


async def test_call_analytics_over_a_week(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    _, agent_id = await _business_with_calls(harness, app_sessions)
    r = await harness.client.get("/api/v1/analytics/calls", params={"days": 7})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["timezone"] == "Asia/Kolkata"
    t = a["totals"]
    assert (t["calls"], t["conversations"], t["transferred"]) == (3, 3, 1)
    assert t["success_rate"] == pytest.approx(2 / 3, abs=1e-3)
    assert t["avg_duration_seconds"] == 90.0 and t["total_minutes"] == 4.5
    assert t["avg_response_ms"] == 1000.0 and t["slowest_response_ms"] == 2400.0
    assert t["cost_usd"] is None  # costs hidden from businesses by default
    days = a["by_day"]
    assert len(days) == 7 and days[-1]["calls"] == 2 and days[0]["calls"] == 0
    assert days[-1]["success_rate"] == 0.5 and days[-2]["calls"] == 1
    assert [(g["agent_id"], g["agent_name"], g["calls"]) for g in a["by_agent"]] == [
        (agent_id, "Desk", 3)
    ]
    month = (await harness.client.get("/api/v1/analytics/calls")).json()["totals"]
    assert (month["calls"], month["no_conversation"]) == (4, 1)
    with_tests = await harness.client.get(
        "/api/v1/analytics/calls", params={"days": 1, "include_tests": True}
    )
    today = with_tests.json()["totals"]
    assert today["calls"] == 3  # two calls today plus the test call
    assert today["no_result"] == 1 and t["no_result"] == 0  # the test call never ended
    other = await harness.client.get(
        "/api/v1/analytics/calls", params={"agent_id": "00000000-0000-0000-0000-000000000000"}
    )
    assert other.json()["totals"]["calls"] == 0 and other.json()["totals"]["success_rate"] is None
    assert (
        await harness.client.get("/api/v1/analytics/calls", params={"days": 0})
    ).status_code == 422


async def test_owner_sees_cost_totals_when_shown(
    app_sessions: async_sessionmaker[AsyncSession],
) -> None:
    async for h in make_harness(app_sessions, show_costs_to_businesses=True):
        await _business_with_calls(h, app_sessions)
        t = (await h.client.get("/api/v1/analytics/calls", params={"days": 7})).json()["totals"]
        assert t["cost_usd"] == pytest.approx(0.03)
        assert t["cost_per_call_usd"] == pytest.approx(0.01) and t["cost_complete"] is True
