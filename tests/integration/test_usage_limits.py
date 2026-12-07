"""Limits per business: calls at once, the monthly allowance, and the warnings about it."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from api_harness import Harness, csrf, make_harness, signup
from livekit import api as lkapi
from sqlalchemy import text, update
from sqlalchemy.engine.url import URL
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_outbound_and_recordings import FakeTelephony, daytime_zone, number

from voice_platform.calls.models import Call, OpenCall
from voice_platform.calls.recorder import CallRecorder
from voice_platform.calls.service import CallSetupError, create_inbound_call, load_call
from voice_platform.cli import set_limits
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.shared.config import get_settings
from voice_platform.usage.alerts import send_usage_alerts
from voice_platform.usage.costing import CallCost
from voice_platform.usage.limits import Limits
from voice_platform.usage.models import OrganizationLimits

pytestmark = pytest.mark.integration

TWO_LINES = Limits(calls_at_once=2)
MONTH = {"monthly_minutes_per_business": 100, "monthly_budget_usd_per_business": 10.0}


@pytest.fixture
async def h(app_sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[Harness]:
    async for harness in make_harness(
        app_sessions, telephony=FakeTelephony(), calls_at_once_per_business=2, **MONTH
    ):
        yield harness


@dataclass
class Business:
    h: Harness
    headers: dict[str, str]
    org_id: uuid.UUID
    agent_id: str
    number_id: str

    async def start_test(self) -> Any:
        return await self.h.client.post(
            f"/api/v1/agents/{self.agent_id}/test-calls", json={}, headers=self.headers
        )

    async def call_out(self) -> Any:
        return await self.h.client.post(
            "/api/v1/calls/outbound",
            json={"phone_number_id": self.number_id, "to": number(), "consent_confirmed": True},
            headers=self.headers,
        )

    async def ring(self, limits: Limits = TWO_LINES) -> Any:
        """Somebody calls the business; the worker picks it up."""
        return await create_inbound_call(
            self.h.sessions,
            {"phone_number_id": self.number_id, "organization_id": str(self.org_id)},
            room_name=f"call-{uuid.uuid4().hex}",
            from_number=number(),
            to_number=None,
            defaults=limits,
        )

    async def usage(self) -> Any:
        r = await self.h.client.get("/api/v1/usage/current")
        assert r.status_code == 200, r.text
        return r.json()

    def recorder(self, call_id: uuid.UUID) -> CallRecorder:
        return CallRecorder(self.h.sessions, self.org_id, call_id)

    async def hang_up(self, call_id: uuid.UUID) -> None:
        rec = self.recorder(call_id)
        rec.end(status="completed", end_reason="caller_hung_up")
        assert await rec.close()

    async def past_call(
        self, minutes: float, cost: str | None, at: datetime | None = None
    ) -> uuid.UUID:
        """A finished call that used this much."""
        loaded = await self.ring(Limits(calls_at_once=1000))
        rec = self.recorder(loaded.call_id)
        rec.save_cost(
            CallCost((), "test"),
            agent_id=loaded.agent_id,
            agent_version_id=loaded.agent_version_id,
            avg_response_ms=None,
            slowest_response_ms=None,
        )
        rec.end(status="completed", end_reason="caller_hung_up")
        assert await rec.close()
        at = at or datetime.now(UTC)
        async with tenant_transaction(self.h.sessions, org_id=self.org_id, user_id=None) as s:
            await s.execute(
                update(Call)
                .where(Call.id == loaded.call_id)
                .values(
                    created_at=at,
                    started_at=at - timedelta(minutes=minutes),
                    ended_at=at,
                    cost_usd=None if cost is None else Decimal(cost),
                )
            )
        return loaded.call_id


@pytest.fixture
async def biz(h: Harness) -> Business:
    headers = csrf(await signup(h, org="Busy Clinic"))
    c = h.client
    await c.patch(
        "/api/v1/organizations/current", json={"timezone": daytime_zone()}, headers=headers
    )
    carrier = (
        await c.post(
            "/api/v1/carriers",
            json={
                "name": "Vobiz",
                "provider": "vobiz",
                "auth_username": "clinic",
                "auth_password": "trunk-pass-123",
                "outbound_address": "sip.example.in:5060",
            },
            headers=headers,
        )
    ).json()
    agent = (await c.post("/api/v1/agents", json={"name": "Desk"}, headers=headers)).json()
    base = f"/api/v1/agents/{agent['id']}/versions"
    version = (await c.post(base, json={}, headers=headers)).json()
    await c.post(f"{base}/{version['id']}/publish", headers=headers)
    phone = await c.post(
        "/api/v1/phone-numbers",
        json={"carrier_id": carrier["id"], "e164": number(), "agent_id": agent["id"]},
        headers=headers,
    )
    assert phone.status_code == 201, phone.text
    org = (await c.get("/api/v1/organizations/current")).json()["id"]
    return Business(h, headers, uuid.UUID(org), agent["id"], phone.json()["id"])


# ---------------------------------------------------------------- calls at once


async def test_a_caller_over_the_limit_is_turned_away_and_recorded(biz: Business) -> None:
    first = await biz.ring()
    await biz.ring()
    assert (await biz.usage())["calls_now"] == 2
    with pytest.raises(CallSetupError) as busy:
        await biz.ring()
    assert busy.value.code == "lines_busy"

    # The business can see the call it missed, and starting its own is refused with a reason.
    missed = (await biz.h.client.get("/api/v1/calls?status=failed")).json()["data"]
    assert [m["end_reason"] for m in missed] == ["all_lines_busy"]
    for refused in (await biz.start_test(), await biz.call_out()):
        assert refused.status_code == 409 and refused.json()["code"] == "lines_busy"

    # A line is free again the moment a call ends.
    await biz.hang_up(first.call_id)
    await biz.ring()


async def test_calls_arriving_together_cannot_pass_the_limit(biz: Business) -> None:
    results = await asyncio.gather(*(biz.ring() for _ in range(8)), return_exceptions=True)
    refused = [r for r in results if isinstance(r, CallSetupError)]
    assert len(refused) == 6 and {r.code for r in refused} == {"lines_busy"}
    assert (await biz.usage())["calls_now"] == 2


async def test_saved_up_test_call_links_cannot_pass_the_limit(biz: Business) -> None:
    """A link holds a line for a minute only, so the limit is checked again on joining."""
    settings = get_settings()  # FakeTelephony signs with these
    verifier = lkapi.TokenVerifier(
        settings.livekit_api_key, settings.livekit_api_secret.get_secret_value()
    )
    metas = []
    for _ in range(2):
        for _ in range(2):
            r = await biz.start_test()
            assert r.status_code == 201, r.text
            token = verifier.verify(r.json()["token"])
            metas.append(json.loads(token.room_config.agents[0].metadata))
        assert (await biz.start_test()).status_code == 409  # both lines reserved
        async with biz.h.sessions() as s, s.begin():
            await s.execute(
                update(OpenCall)
                .where(OpenCall.organization_id == biz.org_id)
                .values(created_at=datetime.now(UTC) - timedelta(minutes=2))
            )
    results = await asyncio.gather(
        *(load_call(biz.h.sessions, m, TWO_LINES) for m in metas), return_exceptions=True
    )
    assert sum(isinstance(r, CallSetupError) and r.code == "lines_busy" for r in results) == 2
    assert (await biz.usage())["calls_now"] == 2


async def test_one_business_does_not_use_up_anothers_lines(biz: Business) -> None:
    await biz.ring()
    await biz.ring()
    other = csrf(await signup(biz.h, org="Quiet Cafe"))
    agent = (await biz.h.client.post("/api/v1/agents", json={"name": "Desk"}, headers=other)).json()
    await biz.h.client.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=other)
    r = await biz.h.client.post(f"/api/v1/agents/{agent['id']}/test-calls", json={}, headers=other)
    assert r.status_code == 201, r.text


# ---------------------------------------------------------------- the month


@pytest.mark.parametrize(("minutes", "cost"), [(100, None), (1, "10.00")])
async def test_a_used_up_month_stops_what_the_business_starts_but_not_its_callers(
    biz: Business, minutes: float, cost: str | None
) -> None:
    assert (await biz.usage())["allowance_used_up"] is False
    await biz.past_call(minutes, cost)
    usage = await biz.usage()
    assert usage["allowance_used"] == 1 and usage["allowance_used_up"] is True
    assert usage["minutes_used"] == minutes and usage["minutes_limit"] == 100
    assert "cost" not in json.dumps(usage) and "usd" not in json.dumps(usage)

    await biz.h.client.post(
        f"/api/v1/agents/{biz.agent_id}/tests/starters", json={}, headers=biz.headers
    )
    run = await biz.h.client.post(
        f"/api/v1/agents/{biz.agent_id}/test-runs", json={}, headers=biz.headers
    )
    for refused in (await biz.start_test(), await biz.call_out(), run):
        assert refused.status_code == 402, refused.text
        assert refused.json()["code"] == "allowance_used_up"
    await biz.ring()  # still answered


async def test_last_month_does_not_count_and_a_call_in_progress_does(biz: Business) -> None:
    await biz.past_call(500, "90", at=datetime.now(UTC) - timedelta(days=40))
    live = await biz.ring()
    async with tenant_transaction(biz.h.sessions, org_id=biz.org_id, user_id=None) as s:
        await s.execute(
            update(Call)
            .where(Call.id == live.call_id)
            .values(started_at=datetime.now(UTC) - timedelta(minutes=30), status="in_progress")
        )
    usage = await biz.usage()
    assert usage["minutes_used"] == pytest.approx(30, abs=0.2)
    assert usage["allowance_used"] == 0.3


async def test_warnings_go_out_once_at_80_and_100_percent(biz: Business) -> None:
    defaults = Limits(monthly_minutes=100)
    owner = (await biz.h.client.get("/api/v1/me")).json()["email"]

    async def check() -> list[str]:
        before = len(biz.h.mailer.sent)
        await send_usage_alerts(biz.h.sessions, biz.h.mailer, defaults, "https://app.test")
        return [m.kind for m in biz.h.mailer.sent[before:] if m.to == owner]

    await biz.past_call(50, None)
    assert await check() == []
    await biz.past_call(35, None)
    assert await check() == ["usage_80"]
    await biz.past_call(1, None)
    assert await check() == []  # already told
    await biz.past_call(20, None)
    assert await check() == ["usage_100"]
    last = next(m for m in reversed(biz.h.mailer.sent) if m.to == owner)
    assert last.link == "https://app.test/home"


# ---------------------------------------------------------------- a business's own limits


async def test_the_operator_sets_limits_and_the_app_cannot(
    biz: Business, test_database: tuple[URL, URL]
) -> None:
    url = test_database[0].render_as_string(hide_password=False)
    settings = get_settings().model_copy(update=MONTH)
    name, use = await set_limits(
        settings, biz.org_id, {"calls_at_once": 3, "monthly_minutes": 0}, url
    )
    assert name == "Busy Clinic"
    assert use.limits == Limits(3, 0, Decimal("10.0"))
    _, use = await set_limits(settings, biz.org_id, {"monthly_budget_usd": Decimal(0)}, url)
    assert use.limits == Limits(3, 0, Decimal(0)) and use.used is None
    await biz.past_call(5000, "900")
    for _ in range(3):
        await biz.ring()
    with pytest.raises(CallSetupError):
        await biz.ring()
    usage = await biz.usage()
    assert usage["calls_at_once"] == 3 and usage["allowance_used"] is None
    _, use = await set_limits(settings, biz.org_id, {"monthly_minutes": None}, url)
    assert use.limits.monthly_minutes == 100

    # Even with a hole in the API, the app's database role can't raise a limit.
    with pytest.raises(DBAPIError, match="permission denied"):
        async with tenant_transaction(biz.h.sessions, org_id=biz.org_id, user_id=None) as s:
            await s.execute(update(OrganizationLimits).values(calls_at_once=1000))
    async with biz.h.sessions() as s:
        assert await s.scalar(text("SELECT count(*) FROM organization_limits")) == 0
