"""Integrations API, messaging adapters and the booking + confirmation flow."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from api_harness import Harness, csrf, signup, unique_email
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_native_calendar import TUESDAY, calendar, config, new_org

from voice_platform.integrations.messaging import LocalOutbox, RecordedMessaging, TwilioSms
from voice_platform.integrations.ports import IntegrationError, OutgoingMessage
from voice_platform.providers.llm.scripted import ScriptedLLMProvider
from voice_platform.runtime.llm import LLMResponse, StopReason, ToolCall, Usage
from voice_platform.runtime.session import CallSession, SessionIdentity
from voice_platform.tools.catalog import PLATFORM_TOOLS
from voice_platform.tools.gateway import ToolGateway
from voice_platform.tools.messaging import compose
from voice_platform.tools.registry import ToolRegistry

pytestmark = pytest.mark.integration

TWILIO = {
    "provider": "twilio_sms",
    "secrets": {"account_sid": "AC" + "a" * 32, "auth_token": "x" * 32},
    "settings": {"from_number": "+14155550123"},
}


async def test_integrations_api(harness: Harness, owner_engine: AsyncEngine) -> None:
    h = harness
    headers = csrf(await signup(h, org="Connected Cafe"))
    providers = (await h.client.get("/api/v1/integrations/providers")).json()
    assert {"native_calendar", "local_outbox", "twilio_sms", "smtp_email"} <= {
        p["key"] for p in providers
    }

    r = await h.client.post(
        "/api/v1/integrations",
        json={"provider": "native_calendar", "settings": {"seats_per_slot": 24}},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    cal = r.json()
    assert cal["settings"]["seats_per_slot"] == 24 and cal["settings"]["slot_minutes"] == 30
    dup = await h.client.post(
        "/api/v1/integrations", json={"provider": "native_calendar"}, headers=headers
    )
    assert dup.status_code == 409
    bad = await h.client.post(
        "/api/v1/integrations",
        json={"provider": "native_calendar", "settings": {"seats_per_slot": -1}},
        headers=headers,
    )
    assert bad.status_code in (409, 422)

    r = await h.client.post("/api/v1/integrations", json=TWILIO, headers=headers)
    assert r.status_code == 201, r.text
    tw = r.json()
    assert tw["has_credentials"] is True and "secrets" not in tw
    assert "x" * 32 not in r.text
    async with owner_engine.connect() as conn:
        stored = await conn.scalar(
            text("SELECT credentials_encrypted FROM integrations WHERE id = :id"), {"id": tw["id"]}
        )
    assert stored and "x" * 32 not in stored  # encrypted at rest
    bad_sid = await h.client.post(
        "/api/v1/integrations",
        json={**TWILIO, "secrets": {"account_sid": "nope", "auth_token": "x" * 32}},
        headers=headers,
    )
    assert bad_sid.status_code == 422 and bad_sid.json()["code"] == "invalid_settings"

    r = await h.client.patch(
        f"/api/v1/integrations/{cal['id']}",
        json={"settings": {"max_party_size": 8}},
        headers=headers,
    )
    assert (
        r.json()["settings"]["max_party_size"] == 8 and r.json()["settings"]["seats_per_slot"] == 24
    )

    assert (
        await h.client.delete(f"/api/v1/integrations/{tw['id']}", headers=headers)
    ).status_code == 204
    async with owner_engine.connect() as conn:
        gone = await conn.scalar(
            text("SELECT credentials_encrypted FROM integrations WHERE id = :id"), {"id": tw["id"]}
        )
    assert gone is None  # secrets erased on disconnect
    listed = (await h.client.get("/api/v1/integrations")).json()
    assert [i["provider"] for i in listed] == ["native_calendar"]

    # Another business sees none of it.
    h.client.cookies.clear()
    await signup(h, org="Other Cafe")
    assert (await h.client.get("/api/v1/integrations")).json() == []
    assert (await h.client.get(f"/api/v1/integrations/{cal['id']}/check")).status_code in (404, 405)


async def test_viewers_cannot_manage_integrations(harness: Harness) -> None:
    h = harness
    headers = csrf(await signup(h, org="Team Cafe"))
    viewer = unique_email()
    await h.client.post(
        "/api/v1/organizations/current/invitations",
        json={"email": viewer, "role": "VIEWER"},
        headers=headers,
    )
    token = h.mailer.last_token("invitation")
    h.client.cookies.clear()
    v = await signup(h, viewer, org="Viewer Home")
    acc = await h.client.post("/api/v1/invitations/accept", json={"token": token}, headers=csrf(v))
    await h.client.post(
        "/api/v1/auth/switch-organization",
        json={"organization_id": acc.json()["organization_id"]},
        headers=csrf(v),
    )
    assert (await h.client.get("/api/v1/integrations")).status_code == 403
    assert (
        await h.client.post(
            "/api/v1/integrations", json={"provider": "local_outbox"}, headers=csrf(v)
        )
    ).status_code == 403


async def test_messages_are_recorded_once_per_key(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    org = await new_org(owner_engine)
    messaging = RecordedMessaging(app_sessions, org, {"sms": LocalOutbox()})
    msg = OutgoingMessage("sms", "+919811122233", "hello", idempotency_key="k-1")
    first = await messaging.send(msg)
    again = await messaging.send(msg)
    assert first.provider_message_id == again.provider_message_id
    async with owner_engine.connect() as conn:
        count = await conn.scalar(
            text("SELECT count(*) FROM outbound_messages WHERE organization_id = :o"), {"o": org}
        )
    assert count == 1
    with pytest.raises(IntegrationError) as no_email:
        await messaging.send(OutgoingMessage("email", "a@b.in", "x", idempotency_key="k-2"))
    assert no_email.value.kind == "unavailable"


async def test_twilio_adapter_request_and_errors() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if b"%2B10000000000" in request.content:
            return httpx.Response(401, json={"message": "auth"})
        return httpx.Response(201, json={"sid": "SM123"})

    client = httpx.AsyncClient(base_url=TwilioSms.BASE, transport=httpx.MockTransport(handler))
    sms = TwilioSms("AC" + "a" * 32, "t" * 32, "+14155550123", client=client)
    receipt = await sms.send(OutgoingMessage("sms", "+919811122233", "Your table is booked."))
    assert receipt.provider_message_id == "SM123"
    assert seen[0].url.path == f"/2010-04-01/Accounts/AC{'a' * 32}/Messages.json"
    assert b"To=%2B919811122233" in seen[0].content and seen[0].headers["authorization"].startswith(
        "Basic "
    )
    with pytest.raises(IntegrationError) as denied:
        await sms.send(OutgoingMessage("sms", "+10000000000", "x"))
    assert denied.value.kind == "unauthorized"


def _tools(*calls: tuple[str, dict[str, Any]]) -> LLMResponse:
    return LLMResponse(
        text="",
        stop_reason=StopReason.TOOL_USE,
        tool_calls=tuple(ToolCall(f"c{i}", n, a) for i, (n, a) in enumerate(calls)),
        usage=Usage(1, 1),
    )


def _say(text_: str) -> LLMResponse:
    return LLMResponse(text=text_, stop_reason=StopReason.END, usage=Usage(1, 1))


async def test_book_a_table_and_text_the_confirmation_on_a_call(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    from voice_platform.agents.config_schema import AgentConfig

    org = await new_org(owner_engine)
    cfg = AgentConfig.model_validate(
        {
            **config().model_dump(mode="json"),
            "tools": [
                {"name": "check_availability", "scopes": ["reservations:read"]},
                {"name": "create_reservation", "scopes": ["reservations:create"]},
                {"name": "send_confirmation", "scopes": ["messages:send"]},
            ],
        }
    )
    day = TUESDAY.isoformat()
    book = {
        "date": day,
        "time": "19:30",
        "party_size": 4,
        "customer_name": "Raj",
        "customer_phone": "+919811122233",
    }
    found: dict[str, str] = {}
    send = lambda _req: _tools(("send_confirmation", {"reference": found["ref"]}))  # noqa: E731
    llm = ScriptedLLMProvider(
        [
            _tools(("check_availability", {"date": day, "time": "19:30", "party_size": 4})),
            _say("We have 7:30. Shall I book it?"),
            _tools(("create_reservation", book)),
            _say("Just to confirm..."),
            _tools(("create_reservation", book)),
            _say("Booked!"),
            send,
            _say("Shall I text it?"),
            send,
            _say("Sent."),
        ]
    )
    registry = ToolRegistry(PLATFORM_TOOLS)
    s = CallSession(
        SessionIdentity(org, uuid.uuid4(), uuid.uuid4(), "Desk", f"call-{uuid.uuid4().hex[:8]}"),
        cfg,
        llm,
        registry,
        ToolGateway(registry),
        services={
            "scheduling": calendar(app_sessions, org),
            "messaging": RecordedMessaging(app_sessions, org, {"sms": LocalOutbox()}),
        },
    )
    s.greeting()
    await s.handle_user_turn("Table for four tomorrow at 7:30?")
    await s.handle_user_turn("Yes please, name Raj, my number is +91 98111 22233")
    assert s.state.pending_confirmation is not None
    assert "Tuesday 1 December at 7:30 pm" in s.state.pending_confirmation.readback
    await s.handle_user_turn("Yes that's right")
    async with owner_engine.connect() as conn:
        ref = await conn.scalar(
            text("SELECT reference FROM bookings WHERE organization_id = :o"), {"o": org}
        )
    assert ref
    found["ref"] = ref
    await s.handle_user_turn("Can you text me the details?")
    async with owner_engine.connect() as conn:
        assert not await conn.scalar(
            text("SELECT count(*) FROM outbound_messages WHERE organization_id = :o"), {"o": org}
        )  # nothing sent before the caller says yes
    await s.handle_user_turn("Yes")
    async with owner_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT to_address, body, status FROM outbound_messages "
                    "WHERE organization_id = :o"
                ),
                {"o": org},
            )
        ).one()
    assert row.to_address == "+919811122233" and row.status == "sent"
    assert row.body == compose("Sunrise Cafe", "reservation", "Tue 1 Dec at 7:30 pm", 4, ref)


async def test_the_calendar_view_shows_who_can_be_booked(harness: Harness) -> None:
    from voice_platform.demo import clinic

    h = harness
    acc = await signup(h, org="Calendar Clinic")
    empty = (await h.client.get("/api/v1/bookings/calendar")).json()
    assert empty == {"timezone": "UTC", "staff": [], "closed_dates": [], "away": {}}
    r = await h.client.post(
        "/api/v1/integrations",
        json={"provider": "native_calendar", "settings": clinic.calendar()},
        headers=csrf(acc),
    )
    assert r.status_code == 201, r.text
    out = (await h.client.get("/api/v1/bookings/calendar")).json()
    assert [p["name"] for p in out["staff"]] == [m["name"] for m in clinic.calendar()["staff"]]
    assert any(c["reason"] == "Christmas" for c in out["closed_dates"])


async def test_sign_up_keeps_the_browsers_time_zone(harness: Harness) -> None:
    for sent, kept in (("Asia/Kolkata", "Asia/Kolkata"), ("Mars/Base", "UTC")):
        r = await harness.client.post(
            "/api/v1/auth/signup",
            json={
                "email": f"tz-{uuid.uuid4().hex[:8]}@example.com",
                "password": "a-long-test-password-1",
                "full_name": "Asha",
                "organization_name": "Zone Clinic",
                "timezone": sent,
            },
        )
        assert r.status_code == 201, r.text
        assert (await harness.client.get("/api/v1/bookings/calendar")).json()["timezone"] == kept
