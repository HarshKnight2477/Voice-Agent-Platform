"""Google Calendar sign-in and calendar-aware bookings, against a simulated Google API
(recorded request/response shapes; no network, no Google account needed)."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timedelta
from datetime import time as clock
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from api_harness import Harness, csrf, signup
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_native_calendar import IST, TUESDAY, calendar, new_org, request

from voice_platform.integrations import google_calendar as g
from voice_platform.integrations.ports import IntegrationError, SlotQuery
from voice_platform.shared.crypto import SecretBox

pytestmark = pytest.mark.integration
BOX = SecretBox([Fernet.generate_key().decode()])


def test_authorization_url_uses_pkce_minimal_scopes_and_sealed_state() -> None:
    org, user = uuid.uuid4(), uuid.uuid4()
    url = g.start_authorization(
        BOX, client_id="cid", redirect_uri="https://app.test/cb", organization_id=org, user_id=user
    )
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
    assert q["access_type"] == "offline" and set(q["scope"].split()) == set(g.SCOPES)
    st = g.read_state(BOX, q["state"])
    assert (st.organization_id, st.user_id) == (org, user)
    assert st.code_verifier not in url  # only its hash leaves the server
    with pytest.raises(IntegrationError):
        g.read_state(BOX, q["state"][:-4] + "AAAA")  # tampered
    with pytest.raises(IntegrationError, match="too long"):
        g.read_state(BOX, q["state"], now=time.time() + g.STATE_TTL_SECONDS + 5)


async def test_code_exchange_requires_offline_access_and_both_scopes() -> None:
    replies = iter(
        [
            {"access_token": "a", "expires_in": 3600, "scope": " ".join(g.SCOPES)},  # no refresh
            {
                "access_token": "a",
                "refresh_token": "r" * 20,
                "expires_in": 3600,
                "scope": g.SCOPES[0],
            },
            {
                "access_token": "a",
                "refresh_token": "r" * 20,
                "expires_in": 3600,
                "scope": " ".join(g.SCOPES),
            },
        ]
    )
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=next(replies)))
    )
    kw: dict[str, Any] = dict(
        client_id="c",
        client_secret="s",
        redirect_uri="u",
        code="x",
        code_verifier="v",
        client=client,
    )
    with pytest.raises(IntegrationError, match="offline"):
        await g.exchange_code(**kw)
    with pytest.raises(IntegrationError, match="allow calendar"):
        await g.exchange_code(**kw)
    tokens = await g.exchange_code(**kw)
    assert tokens.refresh_token == "r" * 20 and tokens.expires_at > time.time()


class FakeGoogle:
    """Just enough of the token, freeBusy and events endpoints."""

    def __init__(self) -> None:
        self.busy: list[tuple[datetime, datetime]] = []
        self.events: dict[str, dict[str, Any]] = {}
        self.fail_insert = False
        self.refresh_status = 200
        self.calls: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.calls.append(f"{req.method} {path}")
        if req.url.host == "oauth2.googleapis.com":
            if self.refresh_status != 200:
                return httpx.Response(self.refresh_status, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600})
        assert req.headers["authorization"].startswith("Bearer ")
        if path.endswith("/freeBusy"):
            body = json.loads(req.content)
            return httpx.Response(
                200,
                json={
                    "calendars": {
                        body["items"][0]["id"]: {
                            "busy": [
                                {"start": s.isoformat(), "end": e.isoformat()} for s, e in self.busy
                            ]
                        }
                    }
                },
            )
        if req.method == "POST" and path.endswith("/events"):
            if self.fail_insert:
                return httpx.Response(500)
            event_id = f"evt{len(self.events) + 1}"
            self.events[event_id] = json.loads(req.content)
            return httpx.Response(200, json={"id": event_id})
        if req.method == "DELETE":
            self.events.pop(path.rsplit("/", 1)[-1], None)
            return httpx.Response(204)
        return httpx.Response(404)


def provider(
    sm: async_sessionmaker[AsyncSession], org: uuid.UUID, fake: FakeGoogle, expired: bool = False
) -> tuple[g.GoogleCalendarScheduling, list[Any], list[str]]:
    saved: list[Any] = []
    reauth: list[str] = []

    async def save(t: Any) -> None:
        saved.append(t)

    async def mark(reason: str) -> None:
        reauth.append(reason)

    client = g.GoogleCalendarClient(
        client_id="c",
        client_secret="s",
        tokens=g.GoogleSecrets(
            refresh_token="r" * 20,
            access_token="" if expired else "live",
            expires_at=0 if expired else time.time() + 3600,
        ),
        calendar_id="primary",
        save_tokens=save,
        mark_reauth=mark,
        client=httpx.AsyncClient(transport=httpx.MockTransport(fake)),
    )
    return (
        g.GoogleCalendarScheduling(calendar(sm, org), client, sm, org, "Sunrise Cafe"),
        saved,
        reauth,
    )


async def test_busy_times_are_skipped_and_bookings_become_events(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    org = await new_org(owner_engine)
    fake = FakeGoogle()
    fake.busy = [
        (datetime.combine(TUESDAY, clock(19, 0), IST), datetime.combine(TUESDAY, clock(20, 0), IST))
    ]
    p, _, _ = provider(app_sessions, org, fake)
    slots = await p.find_slots(SlotQuery("reservation", TUESDAY, clock(19, 0)), limit=10)
    starts = {s.starts_at.astimezone(IST).time() for s in slots}
    # 90-minute reservations overlapping 19:00-20:00 are not offered; 20:00 is.
    assert clock(19, 0) not in starts and clock(18, 0) not in starts and clock(20, 0) in starts
    with pytest.raises(IntegrationError) as busy:
        await p.book(request(clock(19, 0)))
    assert busy.value.kind == "conflict"

    booked = await p.book(request(clock(20, 0), name="Raj"))
    [event] = fake.events.values()
    assert booked.reference in event["description"] and event["summary"].startswith("Raj")
    async with owner_engine.connect() as conn:
        ext = await conn.scalar(
            text("SELECT external_id FROM bookings WHERE reference = :r"), {"r": booked.reference}
        )
    assert ext == "evt1"
    await p.cancel(booked.reference, "Raj")
    assert fake.events == {}


async def test_failed_event_undoes_the_booking(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    org = await new_org(owner_engine)
    fake = FakeGoogle()
    fake.fail_insert = True
    p, _, _ = provider(app_sessions, org, fake)
    with pytest.raises(IntegrationError) as failed:
        await p.book(request(clock(12, 0), name="Asha"))
    assert failed.value.kind == "unavailable"
    async with owner_engine.connect() as conn:
        status = await conn.scalar(
            text("SELECT status FROM bookings WHERE organization_id = :o"), {"o": org}
        )
    assert status == "cancelled"  # the platform and Google never disagree


async def test_tokens_refresh_and_revoked_access_needs_reconnect(
    app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    org = await new_org(owner_engine)
    fake = FakeGoogle()
    p, saved, reauth = provider(app_sessions, org, fake, expired=True)
    await p.find_slots(SlotQuery("reservation", TUESDAY), limit=1)
    assert saved and saved[0].access_token == "fresh" and "POST /token" in fake.calls
    fake.refresh_status = 400
    p2, _, reauth2 = provider(app_sessions, org, fake, expired=True)
    with pytest.raises(IntegrationError) as lost:
        await p2.find_slots(SlotQuery("reservation", TUESDAY), limit=1)
    assert lost.value.kind == "unauthorized" and reauth2 and not reauth


async def test_api_requires_sign_in_and_matching_state(harness: Harness) -> None:
    h = harness
    headers = csrf(await signup(h, org="Calendar Cafe"))
    r = await h.client.post(
        "/api/v1/integrations",
        json={"provider": "google_calendar", "secrets": {"refresh_token": "r" * 20}},
        headers=headers,
    )
    assert r.status_code == 422 and r.json()["code"] == "use_sign_in"
    r = await h.client.post("/api/v1/integrations/google_calendar/authorize", headers=headers)
    assert r.status_code == 409 and r.json()["code"] == "not_configured"
    # A state made for someone else is refused before anything is exchanged.
    foreign = g.start_authorization(
        SecretBox.from_settings(
            h.client._transport.app.dependency_overrides[  # type: ignore[attr-defined]
                __import__("voice_platform.shared.config", fromlist=["get_settings"]).get_settings
            ]()
        ),
        client_id="c",
        redirect_uri="u",
        organization_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
    )
    state = parse_qs(urlsplit(foreign).query)["state"][0]
    r = await h.client.get(
        "/api/v1/integrations/oauth/google/callback", params={"code": "x", "state": state}
    )
    assert r.status_code == 303 and "error=invalid_state" in r.headers["location"]
    _ = timedelta


async def test_cancelling_on_the_dashboard_removes_the_calendar_event(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from voice_platform.integrations import resolve

    h = harness
    acc = await signup(h, org="Dashboard Cafe")
    headers = csrf(acc)
    org = uuid.UUID(acc.json()["organization_id"])
    fake = FakeGoogle()
    p, _, _ = provider(h.sessions, org, fake)
    booked = await p.book(request(clock(20, 0), name="Meera"))
    assert len(fake.events) == 1
    # The dashboard builds the business's own Google client; here it talks to the fake.
    monkeypatch.setattr(resolve, "google_client_for", lambda *a, **k: p._google)
    start = datetime.combine(TUESDAY, clock(0, 0), IST).isoformat()
    bookings = (await h.client.get("/api/v1/bookings", params={"from": start, "days": 1})).json()
    [b] = [x for x in bookings if x["reference"] == booked.reference]
    r = await h.client.post(f"/api/v1/bookings/{b['id']}/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json() == {"status": "cancelled", "calendar": "removed"}
    assert fake.events == {}
    # Cancelling again changes nothing and touches no calendar.
    r = await h.client.post(f"/api/v1/bookings/{b['id']}/cancel", headers=headers)
    assert r.json() == {"status": "cancelled"}
