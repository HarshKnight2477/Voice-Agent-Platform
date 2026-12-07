"""Outgoing calls (API side and worker lookup) and call recordings."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from api_harness import Harness, csrf, make_harness, signup, unique_email
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.calls.recorder import CallRecorder
from voice_platform.calls.service import load_call, within_calling_window
from voice_platform.providers.telephony.livekit_provider import LiveKitProvider
from voice_platform.shared.config import get_settings
from voice_platform.telephony.ports import (
    InboundNumberSpec,
    InboundRouting,
    OutboundTrunkSpec,
    RecordingInfo,
    TelephonyError,
)
from voice_platform.usage.limits import Limits

pytestmark = pytest.mark.integration


@dataclass
class FakeTelephony:
    name: str = "fake"
    outbound: list[OutboundTrunkSpec] = field(default_factory=list)
    dispatched: list[tuple[str, dict[str, object]]] = field(default_factory=list)
    removed_outbound: list[str] = field(default_factory=list)
    recording: RecordingInfo = field(default_factory=lambda: RecordingInfo(status="processing"))
    dispatch_fails: bool = False

    def issue_web_join(self, **kw: Any) -> object:
        # Token signing is local; reuse the real adapter with default settings.
        return LiveKitProvider(get_settings()).issue_web_join(**kw)

    async def check_reachable(self) -> None:
        return None

    async def provision_inbound_number(
        self, spec: InboundNumberSpec, existing: InboundRouting | None = None
    ) -> InboundRouting:
        return existing or InboundRouting(
            f"ST_{secrets.token_hex(4)}", f"SDR_{secrets.token_hex(4)}"
        )

    async def deprovision_inbound_number(self, routing: InboundRouting) -> None:
        return None

    async def provision_outbound_trunk(
        self, spec: OutboundTrunkSpec, existing_trunk_id: str | None = None
    ) -> str:
        self.outbound.append(spec)
        return existing_trunk_id or f"ST_OUT_{secrets.token_hex(4)}"

    async def deprovision_outbound_trunk(self, trunk_id: str) -> None:
        self.removed_outbound.append(trunk_id)

    async def dispatch_agent(self, *, room: str, dispatch_metadata: dict[str, object]) -> None:
        if self.dispatch_fails:
            raise TelephonyError("could not start the agent: unavailable")
        self.dispatched.append((room, dispatch_metadata))

    async def recording_status(self, recording_id: str) -> RecordingInfo:
        return self.recording


@pytest.fixture
def fake() -> FakeTelephony:
    return FakeTelephony()


@pytest.fixture
async def h(
    app_sessions: async_sessionmaker[AsyncSession], fake: FakeTelephony, tmp_path: Path
) -> AsyncIterator[Harness]:
    async for harness in make_harness(app_sessions, telephony=fake, recordings_dir=str(tmp_path)):
        yield harness


def number() -> str:
    return "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))


def daytime_zone() -> str:
    """A time zone where it is currently mid-day, so the calling-hours check passes."""
    hour = datetime.now(UTC).hour
    offset = (13 - hour + 12) % 24 - 12  # hours to add to UTC to land near 13:00
    return f"Etc/GMT{-offset:+d}" if offset else "UTC"


def nighttime_zone() -> str:
    hour = datetime.now(UTC).hour
    offset = (2 - hour + 12) % 24 - 12  # near 02:00
    return f"Etc/GMT{-offset:+d}" if offset else "UTC"


async def _setup(
    h: Harness, *, outbound: bool = True, tz: str | None = None
) -> tuple[dict[str, str], dict[str, object], str]:
    headers = csrf(await signup(h, org="Outbound Clinic"))
    r = await h.client.patch(
        "/api/v1/organizations/current", json={"timezone": tz or daytime_zone()}, headers=headers
    )
    assert r.status_code == 200, r.text
    carrier = {
        "name": "Vobiz",
        "provider": "vobiz",
        "auth_username": "clinic",
        "auth_password": "trunk-pass-123",
    }
    if outbound:
        carrier["outbound_address"] = "sip.example.in:5060"
    c = (await h.client.post("/api/v1/carriers", json=carrier, headers=headers)).json()
    agent = (await h.client.post("/api/v1/agents", json={"name": "Caller"}, headers=headers)).json()
    v = (
        await h.client.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=headers)
    ).json()
    await h.client.post(f"/api/v1/agents/{agent['id']}/versions/{v['id']}/publish", headers=headers)
    n = (
        await h.client.post(
            "/api/v1/phone-numbers",
            json={"carrier_id": c["id"], "e164": number(), "agent_id": agent["id"]},
            headers=headers,
        )
    ).json()
    return headers, n, str(agent["id"])


async def test_outbound_route_uses_inbound_credentials_by_default(
    h: Harness, fake: FakeTelephony
) -> None:
    _, n, _ = await _setup(h)
    assert n["can_call_out"] is True
    spec = fake.outbound[-1]
    assert spec.e164 == n["e164"] and spec.address == "sip.example.in:5060"
    assert spec.auth_username == "clinic" and spec.auth_password == "trunk-pass-123"


async def test_outbound_call_is_recorded_and_dispatched_with_ids_only(
    h: Harness, fake: FakeTelephony, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    headers, n, agent_id = await _setup(h)
    to = number()
    r = await h.client.post(
        "/api/v1/calls/outbound",
        json={"phone_number_id": n["id"], "to": to, "consent_confirmed": True},
        headers=headers,
    )
    assert r.status_code == 202, r.text
    call_id = r.json()["call_id"]
    room, meta = fake.dispatched[-1]
    assert room == f"call-{uuid.UUID(call_id).hex}"
    assert set(meta) == {"call_id", "organization_id", "agent_version_id"}
    loaded = await load_call(app_sessions, meta, Limits())
    assert loaded.direction == "outbound" and loaded.to_number == to
    assert loaded.outbound_trunk_id and str(loaded.agent_id) == agent_id
    detail = (await h.client.get(f"/api/v1/calls/{call_id}")).json()
    assert detail["direction"] == "outbound" and detail["channel"] == "phone"


async def test_outbound_call_refusals(h: Harness, fake: FakeTelephony) -> None:
    headers, n, _ = await _setup(h)
    base = {"phone_number_id": n["id"], "to": number()}
    r = await h.client.post(
        "/api/v1/calls/outbound", json={**base, "consent_confirmed": False}, headers=headers
    )
    assert r.status_code == 422 and r.json()["code"] == "consent_required"
    r = await h.client.post(
        "/api/v1/calls/outbound",
        json={**base, "to": n["e164"], "consent_confirmed": True},
        headers=headers,
    )
    assert r.status_code == 422
    r = await h.client.post(
        "/api/v1/calls/outbound",
        json={**base, "to": "12345", "consent_confirmed": True},
        headers=headers,
    )
    assert r.status_code == 422
    fake.dispatch_fails = True
    r = await h.client.post(
        "/api/v1/calls/outbound", json={**base, "consent_confirmed": True}, headers=headers
    )
    assert r.status_code == 503
    calls = (await h.client.get("/api/v1/calls")).json()["data"]
    assert calls[0]["status"] == "failed" and calls[0]["end_reason"] == "agent_unavailable"


async def test_no_outbound_route_and_night_time_are_refused(h: Harness) -> None:
    headers, n, _ = await _setup(h, outbound=False)
    assert n["can_call_out"] is False
    r = await h.client.post(
        "/api/v1/calls/outbound",
        json={"phone_number_id": n["id"], "to": number(), "consent_confirmed": True},
        headers=headers,
    )
    assert r.status_code == 409 and r.json()["code"] == "outbound_not_set_up"

    h.client.cookies.clear()
    headers, n, _ = await _setup(h, tz=nighttime_zone())
    r = await h.client.post(
        "/api/v1/calls/outbound",
        json={"phone_number_id": n["id"], "to": number(), "consent_confirmed": True},
        headers=headers,
    )
    assert r.status_code == 409 and r.json()["code"] == "outside_calling_hours"


async def test_viewers_cannot_place_calls(h: Harness) -> None:
    headers, n, _ = await _setup(h)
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
    r = await h.client.post(
        "/api/v1/calls/outbound",
        json={"phone_number_id": n["id"], "to": number(), "consent_confirmed": True},
        headers=csrf(v),
    )
    assert r.status_code == 403


def test_calling_window() -> None:
    noon_ist = datetime(2026, 12, 1, 6, 30, tzinfo=UTC)  # 12:00 in India
    late_ist = datetime(2026, 12, 1, 16, 0, tzinfo=UTC)  # 21:30 in India
    early_ist = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)  # 08:30 in India
    assert within_calling_window(noon_ist, "Asia/Kolkata")
    assert not within_calling_window(late_ist, "Asia/Kolkata")
    assert not within_calling_window(early_ist, "Asia/Kolkata")


async def test_recording_status_listen_and_download(
    h: Harness, fake: FakeTelephony, app_sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    headers = csrf(await signup(h, org="Recorded Cafe"))
    agent = (await h.client.post("/api/v1/agents", json={"name": "Desk"}, headers=headers)).json()
    await h.client.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=headers)
    call = (
        await h.client.post(f"/api/v1/agents/{agent['id']}/test-calls", json={}, headers=headers)
    ).json()
    assert (await h.client.get(f"/api/v1/calls/{call['call_id']}/recording")).status_code == 404

    org_id = uuid.UUID((await h.client.get("/api/v1/organizations/current")).json()["id"])
    recorder = CallRecorder(app_sessions, org_id, uuid.UUID(call["call_id"]))
    key = f"{org_id.hex}/{uuid.UUID(call['call_id']).hex}.ogg"
    recorder.recording_started("EG_test", key)
    recorder.recording_stopped()
    assert await recorder.close()

    r = (await h.client.get(f"/api/v1/calls/{call['call_id']}/recording")).json()
    assert r["status"] == "processing" and r["audio_url"] is None
    assert (
        await h.client.get(f"/api/v1/calls/{call['call_id']}/recording/audio")
    ).status_code == 409

    (tmp_path / org_id.hex).mkdir()
    (tmp_path / key).write_bytes(b"OggS fake audio")
    fake.recording = RecordingInfo(status="ready", duration_seconds=12.5, size_bytes=15)
    r = (await h.client.get(f"/api/v1/calls/{call['call_id']}/recording")).json()
    assert r["status"] == "ready" and r["duration_seconds"] == 12.5 and r["audio_url"]
    audio = await h.client.get(r["audio_url"])
    assert audio.status_code == 200 and audio.content == b"OggS fake audio"
    assert audio.headers["content-type"] == "audio/ogg"
    dl = await h.client.get(r["audio_url"] + "?download=true")
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]

    # Another organization sees nothing.
    h.client.cookies.clear()
    await signup(h, org="Other")
    assert (await h.client.get(f"/api/v1/calls/{call['call_id']}/recording")).status_code == 404


async def test_carrier_update_resends_numbers_and_delete_needs_no_numbers(
    h: Harness, fake: FakeTelephony
) -> None:
    headers, n, _ = await _setup(h)
    carrier_id = n["carrier_id"]
    sent = len(fake.outbound)
    r = await h.client.patch(
        f"/api/v1/carriers/{carrier_id}",
        json={"outbound_password": "new-outbound-pass"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert len(fake.outbound) == sent + 1
    assert fake.outbound[-1].auth_password == "new-outbound-pass"
    # Switching outbound off removes the route.
    r = await h.client.patch(
        f"/api/v1/carriers/{carrier_id}", json={"outbound_address": None}, headers=headers
    )
    assert r.json()["outbound_address"] is None and fake.removed_outbound
    number = (await h.client.get(f"/api/v1/phone-numbers/{n['id']}")).json()
    assert number["can_call_out"] is False
    # Can't leave the carrier unsecured.
    r = await h.client.patch(
        f"/api/v1/carriers/{carrier_id}", json={"auth_password": ""}, headers=headers
    )
    assert r.status_code == 422 and r.json()["code"] == "carrier_unsecured"
    # Delete is refused while a number uses it, then allowed.
    r = await h.client.delete(f"/api/v1/carriers/{carrier_id}", headers=headers)
    assert r.status_code == 409
    await h.client.delete(f"/api/v1/phone-numbers/{n['id']}", headers=headers)
    r = await h.client.delete(f"/api/v1/carriers/{carrier_id}", headers=headers)
    assert r.status_code == 204
    assert (await h.client.get("/api/v1/carriers")).json()["data"] == []


async def test_outgoing_calls_per_hour_are_capped_per_business(
    app_sessions: async_sessionmaker[AsyncSession], fake: FakeTelephony, tmp_path: Path
) -> None:
    """A taken-over account can't run up a phone bill: new calls stop at the hourly cap."""
    async for h in make_harness(
        app_sessions, telephony=fake, recordings_dir=str(tmp_path), outbound_calls_per_hour=2
    ):
        headers, n, _ = await _setup(h)
        body = {"phone_number_id": n["id"], "consent_confirmed": True}
        for _ in range(2):
            r = await h.client.post(
                "/api/v1/calls/outbound", json={**body, "to": number()}, headers=headers
            )
            assert r.status_code == 202, r.text
        refused = await h.client.post(
            "/api/v1/calls/outbound", json={**body, "to": number()}, headers=headers
        )
        assert refused.status_code == 429
        assert len(fake.dispatched) == 2
