"""Browser test calls, call storage and the inspector API, against PostgreSQL and the local
LiveKit server from compose.yaml."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from api_harness import Harness, csrf, make_harness, signup, unique_email
from livekit import api as lkapi
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.calls.recorder import CallRecorder
from voice_platform.calls.service import CallSetupError, load_call
from voice_platform.providers.telephony.livekit_provider import LiveKitProvider
from voice_platform.runtime.llm import Usage
from voice_platform.runtime.session import TurnMetrics, TurnResult
from voice_platform.shared.config import Settings, get_settings
from voice_platform.tools.base import ToolContext
from voice_platform.tools.gateway import Outcome, ToolExecutionRecord
from voice_platform.usage.costing import PriceBook, UsageLine
from voice_platform.usage.limits import Limits

pytestmark = pytest.mark.integration


def _verifier() -> lkapi.TokenVerifier:
    # The harness builds its settings without .env, so tokens are signed with the defaults.
    f = Settings.model_fields
    return lkapi.TokenVerifier(
        f["livekit_api_key"].default, f["livekit_api_secret"].default.get_secret_value()
    )


async def agent_with_version(h: Harness, version: bool = True) -> tuple[dict[str, str], str]:
    headers = csrf(await signup(h, org="Test Diner"))
    agent = (
        await h.client.post(
            "/api/v1/agents",
            json={"name": "Desk", "template_key": "restaurant_receptionist"},
            headers=headers,
        )
    ).json()
    if version:
        await h.client.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=headers)
    return headers, agent["id"]


async def test_test_call_needs_a_version(harness: Harness) -> None:
    headers, agent_id = await agent_with_version(harness, version=False)
    r = await harness.client.post(f"/api/v1/agents/{agent_id}/test-calls", json={}, headers=headers)
    assert r.status_code == 409 and r.json()["code"] == "no_version"


async def test_test_call_token_dispatches_the_agent_with_ids_only(harness: Harness) -> None:
    h = harness
    headers, agent_id = await agent_with_version(h)
    r = await h.client.post(f"/api/v1/agents/{agent_id}/test-calls", json={}, headers=headers)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["room"] == f"call-{uuid.UUID(body['call_id']).hex}"

    claims = _verifier().verify(body["token"])
    assert claims.video.room == body["room"] and claims.video.room_join
    dispatch = claims.room_config.agents[0]
    assert dispatch.agent_name == "voice-agent"
    meta = json.loads(dispatch.metadata)
    assert set(meta) == {"call_id", "organization_id", "agent_version_id"}

    calls = (await h.client.get("/api/v1/calls")).json()["data"]
    assert calls[0]["id"] == body["call_id"] and calls[0]["status"] == "created"


async def _start_call(h: Harness) -> tuple[dict[str, str], dict[str, Any]]:
    headers, agent_id = await agent_with_version(h)
    body = (
        await h.client.post(f"/api/v1/agents/{agent_id}/test-calls", json={}, headers=headers)
    ).json()
    claims = _verifier().verify(body["token"])
    return headers, json.loads(claims.room_config.agents[0].metadata)


async def test_worker_side_recording_shows_up_in_the_inspector(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    h = harness
    _, meta = await _start_call(h)
    loaded = await load_call(app_sessions, meta, Limits())
    assert loaded.config.business.name == "Test Diner"

    rec = CallRecorder(app_sessions, loaded.organization_id, loaded.call_id)
    rec.mark_started()
    turn = TurnResult(
        say="We open at eleven.",
        metrics=TurnMetrics(total_ms=850, usage=Usage(120, 15)),
        events=[{"type": "llm_response", "latency_ms": 600}],
    )
    rec.record_turn("When do you open?", turn, turns=1, intent="hours")
    await rec.record(
        ToolExecutionRecord(
            organization_id=str(loaded.organization_id),
            agent_id=str(loaded.agent_id),
            agent_version_id=str(loaded.agent_version_id),
            call_id=str(loaded.call_id),
            tool="get_hours",
            outcome=Outcome.OK,
            arguments={},
            latency_ms=3.2,
            attempts=1,
            idempotency_key="k",
            at=datetime.now(UTC),
        )
    )
    ctx: Any = ToolContext.__new__(ToolContext)
    ref = await rec.save(
        ctx,
        {
            "caller_name": "Asha",
            "callback_number": "+919800000000",
            "message": "Call back",
            "idempotency_key": "idem-1",
        },
    )
    assert ref
    rec.end(status="completed", end_reason="caller_hung_up", outcome="answered")
    assert await rec.close()

    detail = (await h.client.get(f"/api/v1/calls/{loaded.call_id}")).json()
    assert detail["status"] == "completed" and detail["turns"] == 1 and detail["intent"] == "hours"
    assert [(t["role"], t["text"]) for t in detail["transcript"]] == [
        ("caller", "When do you open?"),
        ("agent", "We open at eleven."),
    ]
    assert detail["timeline"][0]["type"] == "llm_response"
    assert detail["tools"][0]["tool"] == "get_hours"
    assert (detail["input_tokens"], detail["output_tokens"]) == (120, 15)
    assert detail["duration_seconds"] is not None

    with pytest.raises(CallSetupError):  # a call can only be loaded once, while 'created'
        await load_call(app_sessions, meta, Limits())


async def test_forged_metadata_finds_nothing(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    _, meta = await _start_call(harness)
    harness.client.cookies.clear()
    other_org = (await signup(harness, org="Other")).json()["organization_id"]
    with pytest.raises(CallSetupError):
        await load_call(app_sessions, {**meta, "organization_id": other_org}, Limits())
    with pytest.raises(CallSetupError):
        await load_call(app_sessions, {**meta, "agent_version_id": str(uuid.uuid4())}, Limits())


async def test_transcript_needs_its_own_permission(harness: Harness) -> None:
    h = harness
    owner_email = unique_email()
    headers = csrf(await signup(h, owner_email, org="Perm Diner"))
    agent = (await h.client.post("/api/v1/agents", json={"name": "Desk"}, headers=headers)).json()
    await h.client.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=headers)
    call = (
        await h.client.post(f"/api/v1/agents/{agent['id']}/test-calls", json={}, headers=headers)
    ).json()
    viewer_email = unique_email()
    inv = await h.client.post(
        "/api/v1/organizations/current/invitations",
        json={"email": viewer_email, "role": "VIEWER"},
        headers=headers,
    )
    assert inv.status_code == 201
    token = h.mailer.last_token("invitation")
    h.client.cookies.clear()
    v = await signup(h, viewer_email, org="Viewer Home")
    acc = await h.client.post("/api/v1/invitations/accept", json={"token": token}, headers=csrf(v))
    org_id = acc.json()["organization_id"]
    await h.client.post(
        "/api/v1/auth/switch-organization", json={"organization_id": org_id}, headers=csrf(v)
    )
    detail = (await h.client.get(f"/api/v1/calls/{call['call_id']}")).json()
    assert detail["id"] == call["call_id"] and detail["transcript"] is None
    denied = await h.client.post(
        f"/api/v1/agents/{agent['id']}/test-calls", json={}, headers=csrf(v)
    )
    assert denied.status_code == 403  # viewers can't start (billable) test calls


async def test_local_livekit_server_is_reachable() -> None:
    await LiveKitProvider(get_settings()).check_reachable()


async def test_hanging_up_ends_the_room_and_is_safe_to_repeat() -> None:
    settings = get_settings()
    provider, room = LiveKitProvider(settings), f"hang-up-{uuid.uuid4().hex}"
    async with provider._api() as lk:
        await lk.room.create_room(lkapi.CreateRoomRequest(name=room))
    assert room in await provider.active_rooms()
    await provider.hang_up(room)
    assert room not in await provider.active_rooms()
    await provider.hang_up(room)  # already over


async def test_call_history_filters(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    h = harness
    headers, agent_id = await agent_with_version(h)
    ids = []
    for _ in range(3):
        body = (
            await h.client.post(f"/api/v1/agents/{agent_id}/test-calls", json={}, headers=headers)
        ).json()
        ids.append(body["call_id"])
    meta = json.loads(_verifier().verify(body["token"]).room_config.agents[0].metadata)
    loaded = await load_call(app_sessions, meta, Limits())
    rec = CallRecorder(app_sessions, loaded.organization_id, loaded.call_id)
    rec.mark_started()
    rec.end(status="completed", end_reason="caller_hung_up", outcome="task_completed")
    assert await rec.close()

    async def ids_for(**query: str) -> list[str]:
        r = await h.client.get("/api/v1/calls", params=query)
        assert r.status_code == 200, r.text
        return [c["id"] for c in r.json()["data"]]

    assert await ids_for(outcome="task_completed") == [ids[2]]
    assert await ids_for(status="created") == [ids[1], ids[0]]
    assert len(await ids_for(direction="test", agent_id=agent_id)) == 3
    assert await ids_for(direction="inbound") == []
    assert await ids_for(since="2999-01-01T00:00:00Z") == []
    assert len(await ids_for(until="2999-01-01T00:00:00Z")) == 3
    assert await ids_for(number="98765") == []  # test calls have no phone numbers
    bad = await h.client.get("/api/v1/calls", params={"outcome": "booked"})
    assert bad.status_code == 422
    page = (await h.client.get("/api/v1/calls", params={"limit": 2})).json()
    assert page["next_cursor"] and page["data"][0]["from_number"] is None


async def _call_with_cost(h: Harness, sm: async_sessionmaker[AsyncSession]) -> tuple[str, str]:
    """An ended test call with saved usage: one priced line, one with no price."""
    headers, agent_id = await agent_with_version(h)
    body = (
        await h.client.post(f"/api/v1/agents/{agent_id}/test-calls", json={}, headers=headers)
    ).json()
    meta = json.loads(_verifier().verify(body["token"]).room_config.agents[0].metadata)
    loaded = await load_call(sm, meta, Limits())
    rec = CallRecorder(sm, loaded.organization_id, loaded.call_id)
    rec.mark_started()
    book = PriceBook.from_dict(
        {
            "version": "t1",
            "rates": [
                {
                    "kind": "agent_minutes",
                    "provider": "livekit_cloud",
                    "price_usd": 0.01,
                    "effective_from": "2026-01-01",
                }
            ],
        }
    )
    cost = book.price(
        [
            UsageLine("agent_minutes", "livekit_cloud", "*", Decimal("2.5")),
            UsageLine("tts_characters", "somevoice", "v1", Decimal(300)),
        ],
        datetime.now(UTC),
    )
    for _ in range(2):  # saving twice keeps one row per kind, provider and model
        rec.save_cost(
            cost,
            agent_id=loaded.agent_id,
            agent_version_id=loaded.agent_version_id,
            avg_response_ms=850.0,
            slowest_response_ms=1400.0,
        )
    rec.end(status="completed", end_reason="caller_hung_up", outcome="answered")
    assert await rec.close()
    return body["call_id"], agent_id


async def test_call_usage_shows_and_cost_only_when_allowed(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    # Costs hidden from businesses (the default): usage and response times only.
    call_id, _ = await _call_with_cost(harness, app_sessions)
    detail = (await harness.client.get(f"/api/v1/calls/{call_id}")).json()
    assert detail["avg_response_ms"] == 850.0 and detail["slowest_response_ms"] == 1400.0
    assert detail["cost_usd"] is None and detail["cost_complete"] is None
    assert [(u["kind"], u["quantity"], u["unit"], u["cost_usd"]) for u in detail["usage"]] == [
        ("agent_minutes", 2.5, "minutes", None),
        ("tts_characters", 300.0, "characters", None),
    ]
    listed = (await harness.client.get("/api/v1/calls")).json()["data"][0]
    assert listed["avg_response_ms"] == 850.0 and listed["cost_usd"] is None


async def test_owner_sees_costs_when_the_platform_shows_them(
    app_sessions: async_sessionmaker[AsyncSession],
) -> None:
    async for h in make_harness(app_sessions, show_costs_to_businesses=True):
        call_id, _ = await _call_with_cost(h, app_sessions)
        detail = (await h.client.get(f"/api/v1/calls/{call_id}")).json()
        assert detail["cost_usd"] == 0.025
        assert detail["cost_complete"] is False  # the voice has no price set
        assert [u["cost_usd"] for u in detail["usage"]] == [0.025, None]
        assert (await h.client.get("/api/v1/calls")).json()["data"][0]["cost_usd"] == 0.025
