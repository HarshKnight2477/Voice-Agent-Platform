"""Carriers and phone numbers: API, routing to agents, tenant isolation, and the worker-side
lookup for an inbound phone call. One test talks to the real local LiveKit server."""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass, field

import pytest
from api_harness import Harness, csrf, make_harness, signup
from livekit import api as lkapi
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.calls.service import CallSetupError, create_inbound_call
from voice_platform.shared.config import get_settings
from voice_platform.telephony.ports import InboundNumberSpec, InboundRouting, TelephonyError
from voice_platform.usage.limits import Limits

pytestmark = pytest.mark.integration


@dataclass
class FakeTelephony:
    """Records what would be sent to the media server; can be told to fail."""

    name: str = "fake"
    fail: bool = False
    provisioned: list[InboundNumberSpec] = field(default_factory=list)
    removed: list[InboundRouting] = field(default_factory=list)

    def issue_web_join(self, **_: object) -> object:
        raise NotImplementedError

    async def check_reachable(self) -> None:
        return None

    async def provision_inbound_number(
        self, spec: InboundNumberSpec, existing: InboundRouting | None = None
    ) -> InboundRouting:
        if self.fail:
            raise TelephonyError("media server rejected the number: unavailable")
        self.provisioned.append(spec)
        return existing or InboundRouting(
            f"ST_{uuid.uuid4().hex[:8]}", f"SDR_{uuid.uuid4().hex[:8]}"
        )

    async def deprovision_inbound_number(self, routing: InboundRouting) -> None:
        self.removed.append(routing)


@pytest.fixture
def fake() -> FakeTelephony:
    return FakeTelephony()


@pytest.fixture
async def h(app_sessions: async_sessionmaker[AsyncSession], fake: FakeTelephony) -> Harness:
    gen = make_harness(app_sessions, telephony=fake)
    harness = await gen.__anext__()
    yield harness  # type: ignore[misc]
    await gen.aclose()


def indian_number() -> str:
    return "+9198" + "".join(secrets.choice("0123456789") for _ in range(8))


async def _owner(h: Harness, org: str = "Clinic") -> dict[str, str]:
    return csrf(await signup(h, org=org))


async def _carrier(h: Harness, headers: dict[str, str]) -> dict[str, object]:
    r = await h.client.post(
        "/api/v1/carriers",
        json={
            "name": "Vobiz main",
            "provider": "vobiz",
            "auth_username": "clinic",
            "auth_password": "s3cret-trunk-pass",
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _published_agent(h: Harness, headers: dict[str, str]) -> str:
    agent = (
        await h.client.post("/api/v1/agents", json={"name": "Front desk"}, headers=headers)
    ).json()
    v = (
        await h.client.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=headers)
    ).json()
    r = await h.client.post(
        f"/api/v1/agents/{agent['id']}/versions/{v['id']}/publish", headers=headers
    )
    assert r.status_code == 200, r.text
    return str(agent["id"])


async def test_carrier_password_is_encrypted_and_never_returned(
    h: Harness, owner_engine: object
) -> None:
    headers = await _owner(h)
    carrier = await _carrier(h, headers)
    assert carrier["has_password"] is True and "auth_password" not in carrier
    listed = (await h.client.get("/api/v1/carriers")).json()["data"]
    assert "s3cret" not in str(listed)
    async with owner_engine.connect() as conn:  # type: ignore[attr-defined]
        stored = await conn.scalar(
            text("SELECT auth_password_encrypted FROM carriers WHERE id = :id"),
            {"id": carrier["id"]},
        )
    assert stored and "s3cret" not in stored


async def test_carrier_must_be_secured(h: Harness) -> None:
    headers = await _owner(h)
    r = await h.client.post("/api/v1/carriers", json={"name": "Open"}, headers=headers)
    assert r.status_code == 422 and r.json()["code"] == "carrier_unsecured"
    r = await h.client.post(
        "/api/v1/carriers",
        json={"name": "By IP", "allowed_addresses": ["not-an-ip"]},
        headers=headers,
    )
    assert r.status_code == 422 and r.json()["code"] == "invalid_address"


async def test_add_number_provisions_routing_with_ids_only(h: Harness, fake: FakeTelephony) -> None:
    headers = await _owner(h)
    carrier = await _carrier(h, headers)
    agent_id = await _published_agent(h, headers)
    raw = indian_number()
    spaced = f"{raw[:3]} {raw[3:8]} {raw[8:]}"
    r = await h.client.post(
        "/api/v1/phone-numbers",
        json={
            "carrier_id": carrier["id"],
            "e164": spaced,
            "label": "Reception",
            "agent_id": agent_id,
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    number = r.json()
    assert number["e164"] == raw and number["status"] == "active"
    spec = fake.provisioned[-1]
    assert spec.e164 == raw and spec.auth_password == "s3cret-trunk-pass"
    assert set(spec.dispatch_metadata) == {"phone_number_id", "organization_id"}
    assert "Clinic" not in spec.name  # no business names on the media server

    dup = await h.client.post(
        "/api/v1/phone-numbers", json={"carrier_id": carrier["id"], "e164": raw}, headers=headers
    )
    assert dup.status_code == 409 and dup.json()["code"] == "number_in_use"


async def test_media_server_failure_is_visible_and_retryable(
    h: Harness, fake: FakeTelephony
) -> None:
    headers = await _owner(h)
    carrier = await _carrier(h, headers)
    fake.fail = True
    number = (
        await h.client.post(
            "/api/v1/phone-numbers",
            json={"carrier_id": carrier["id"], "e164": indian_number()},
            headers=headers,
        )
    ).json()
    assert number["status"] == "error" and "unavailable" in number["last_error"]
    fake.fail = False
    r = await h.client.post(f"/api/v1/phone-numbers/{number['id']}/retry", headers=headers)
    assert r.json()["status"] == "active" and r.json()["last_error"] is None


async def test_reassign_and_remove(h: Harness, fake: FakeTelephony) -> None:
    headers = await _owner(h)
    carrier = await _carrier(h, headers)
    agent_id = await _published_agent(h, headers)
    number = (
        await h.client.post(
            "/api/v1/phone-numbers",
            json={"carrier_id": carrier["id"], "e164": indian_number()},
            headers=headers,
        )
    ).json()
    provisioned_before = len(fake.provisioned)
    r = await h.client.patch(
        f"/api/v1/phone-numbers/{number['id']}", json={"agent_id": agent_id}, headers=headers
    )
    assert r.json()["agent_id"] == agent_id
    assert len(fake.provisioned) == provisioned_before  # routing change is database-only
    r = await h.client.patch(
        f"/api/v1/phone-numbers/{number['id']}", json={"label": "After hours"}, headers=headers
    )
    assert r.json()["label"] == "After hours" and r.json()["agent_id"] == agent_id

    r = await h.client.delete(f"/api/v1/phone-numbers/{number['id']}", headers=headers)
    assert r.status_code == 204 and fake.removed
    assert (await h.client.get(f"/api/v1/phone-numbers/{number['id']}")).status_code == 404
    # The number can be connected again after removal.
    again = await h.client.post(
        "/api/v1/phone-numbers",
        json={"carrier_id": carrier["id"], "e164": number["e164"]},
        headers=headers,
    )
    assert again.status_code == 201


async def test_other_organizations_cannot_see_or_use_numbers_carriers_or_agents(
    h: Harness,
) -> None:
    a = await _owner(h, "Org A")
    carrier_a = await _carrier(h, a)
    agent_a = await _published_agent(h, a)
    number_a = (
        await h.client.post(
            "/api/v1/phone-numbers",
            json={"carrier_id": carrier_a["id"], "e164": indian_number()},
            headers=a,
        )
    ).json()

    b = await _owner(h, "Org B")  # signing up switches the client's session to org B
    assert (await h.client.get("/api/v1/phone-numbers")).json()["data"] == []
    assert (await h.client.get("/api/v1/carriers")).json()["data"] == []
    assert (await h.client.get(f"/api/v1/phone-numbers/{number_a['id']}")).status_code == 404
    r = await h.client.post(
        "/api/v1/phone-numbers",
        json={"carrier_id": carrier_a["id"], "e164": indian_number()},
        headers=b,
    )
    assert r.status_code == 404
    carrier_b = await _carrier(h, b)
    r = await h.client.post(
        "/api/v1/phone-numbers",
        json={"carrier_id": carrier_b["id"], "e164": indian_number(), "agent_id": agent_a},
        headers=b,
    )
    assert r.status_code == 404 and r.json()["code"] == "agent_not_found"
    # Org A's number can't be claimed by org B either.
    r = await h.client.post(
        "/api/v1/phone-numbers",
        json={"carrier_id": carrier_b["id"], "e164": number_a["e164"]},
        headers=b,
    )
    assert r.status_code == 409


async def test_invalid_numbers_are_rejected(h: Harness) -> None:
    headers = await _owner(h)
    carrier = await _carrier(h, headers)
    for bad in ("09800000000", "+0123456789", "+91abc"):
        r = await h.client.post(
            "/api/v1/phone-numbers",
            json={"carrier_id": carrier["id"], "e164": bad + "00"},
            headers=headers,
        )
        assert r.status_code == 422, bad


async def test_inbound_call_resolves_to_the_published_version(
    h: Harness, fake: FakeTelephony, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    headers = await _owner(h)
    carrier = await _carrier(h, headers)
    number = (
        await h.client.post(
            "/api/v1/phone-numbers",
            json={"carrier_id": carrier["id"], "e164": indian_number()},
            headers=headers,
        )
    ).json()
    meta = fake.provisioned[-1].dispatch_metadata

    with pytest.raises(CallSetupError) as no_agent:
        await create_inbound_call(
            app_sessions,
            meta,
            room_name="call-x",
            from_number=None,
            to_number=None,
            defaults=Limits(),
        )
    assert no_agent.value.code == "no_agent"

    draft_agent = (
        await h.client.post("/api/v1/agents", json={"name": "Draft"}, headers=headers)
    ).json()
    await h.client.patch(
        f"/api/v1/phone-numbers/{number['id']}",
        json={"agent_id": draft_agent["id"]},
        headers=headers,
    )
    with pytest.raises(CallSetupError) as unpublished:
        await create_inbound_call(
            app_sessions,
            meta,
            room_name="call-x",
            from_number=None,
            to_number=None,
            defaults=Limits(),
        )
    assert unpublished.value.code == "not_published"

    agent_id = await _published_agent(h, headers)
    await h.client.patch(
        f"/api/v1/phone-numbers/{number['id']}", json={"agent_id": agent_id}, headers=headers
    )
    loaded = await create_inbound_call(
        app_sessions,
        meta,
        room_name="call-abc",
        from_number="+919811112222",
        to_number=number["e164"],
        defaults=Limits(),
    )
    assert str(loaded.agent_id) == agent_id
    call = (await h.client.get(f"/api/v1/calls/{loaded.call_id}")).json()
    assert call["direction"] == "inbound" and call["channel"] == "phone"

    # A forged organization id finds nothing (RLS).
    forged = {**meta, "organization_id": str(uuid.uuid4())}
    with pytest.raises(CallSetupError) as nf:
        await create_inbound_call(
            app_sessions,
            forged,
            room_name="call-y",
            from_number=None,
            to_number=None,
            defaults=Limits(),
        )
    assert nf.value.code == "not_found"


async def test_signed_out_requests_are_refused(h: Harness) -> None:
    await _owner(h)
    h.client.cookies.clear()
    assert (await h.client.get("/api/v1/phone-numbers")).status_code == 401
    assert (await h.client.get("/api/v1/carriers")).status_code == 401


async def test_real_livekit_trunk_lifecycle(app_sessions: async_sessionmaker[AsyncSession]) -> None:
    """Against the local LiveKit server (keys from .env): adding a number creates a trunk
    and dispatch rule there; removing it deletes both."""
    real = get_settings()
    gen = make_harness(
        app_sessions,
        livekit_url=real.livekit_url,
        livekit_api_key=real.livekit_api_key,
        livekit_api_secret=real.livekit_api_secret,
    )
    h = await gen.__anext__()
    try:
        headers = await _owner(h)
        carrier = await _carrier(h, headers)
        number = (
            await h.client.post(
                "/api/v1/phone-numbers",
                json={"carrier_id": carrier["id"], "e164": indian_number()},
                headers=headers,
            )
        ).json()
        assert number["status"] == "active", number
        url = real.livekit_url.replace("ws://", "http://").replace("wss://", "https://")
        async with lkapi.LiveKitAPI(
            url, real.livekit_api_key, real.livekit_api_secret.get_secret_value()
        ) as lk:
            trunks = await lk.sip.list_inbound_trunk(lkapi.ListSIPInboundTrunkRequest())
            mine = [t for t in trunks.items if number["e164"] in t.numbers]
            assert len(mine) == 1 and mine[0].auth_username == "clinic"
            rules = await lk.sip.list_dispatch_rule(lkapi.ListSIPDispatchRuleRequest())
            assert [r for r in rules.items if mine[0].sip_trunk_id in r.trunk_ids]
            r = await h.client.delete(f"/api/v1/phone-numbers/{number['id']}", headers=headers)
            assert r.status_code == 204
            trunks = await lk.sip.list_inbound_trunk(lkapi.ListSIPInboundTrunkRequest())
            assert not [t for t in trunks.items if number["e164"] in t.numbers]
    finally:
        await gen.aclose()
