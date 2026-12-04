"""Agent tests through the API: starter tests, a queued run processed by the runner,
results per scenario, and the guards around starting runs."""

from __future__ import annotations

import uuid

import pytest
from api_harness import Harness, csrf, signup
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.agent_tests.worker import run_once
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.providers.llm.scripted import ScriptedLLMProvider
from voice_platform.runtime.llm import LLMResponse, StopReason, Usage

pytestmark = pytest.mark.integration


def scripted() -> ScriptedLLMProvider:
    say = lambda t: LLMResponse(text=t, stop_reason=StopReason.END, usage=Usage(3, 2))  # noqa: E731
    return ScriptedLLMProvider([say(f"Sure thing, number {i}.") for i in range(200)])


async def test_starter_tests_run_against_the_newest_version(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    h = harness
    headers = csrf(await signup(h, org="Test Diner"))
    agent = (
        await h.client.post(
            "/api/v1/agents",
            json={"name": "Desk", "template_key": "restaurant_receptionist"},
            headers=headers,
        )
    ).json()
    base = f"/api/v1/agents/{agent['id']}"
    no_tests = await h.client.post(f"{base}/test-runs", json={}, headers=headers)
    assert no_tests.status_code == 409 and no_tests.json()["code"] == "no_tests"

    added = (await h.client.post(f"{base}/tests/starters", headers=headers)).json()["added"]
    names = [s["name"] for s in added]
    assert names[:2] == ["Table reservation", "Callback request"]
    again = (await h.client.post(f"{base}/tests/starters", headers=headers)).json()["added"]
    assert again == []  # the same tests aren't added twice

    custom = await h.client.post(
        f"{base}/tests",
        json={
            "name": "Never mentions a competitor",
            "caller_lines": ["Are you better than the place next door?"],
            "expect": {"never_says": ["next door is better"], "outcome": "answered"},
        },
        headers=headers,
    )
    assert custom.status_code == 201, custom.text
    bad = await h.client.post(
        f"{base}/tests",
        json={"name": "x", "caller_lines": [], "expect": {"outcome": "booked"}},
        headers=headers,
    )
    assert bad.status_code == 422
    no_version = await h.client.post(f"{base}/test-runs", json={}, headers=headers)
    assert no_version.json()["code"] == "no_version"

    await h.client.post(f"{base}/versions", json={}, headers=headers)
    run = await h.client.post(f"{base}/test-runs", json={}, headers=headers)
    assert run.status_code == 202 and run.json()["status"] == "queued"
    assert run.json()["version_number"] == 1
    busy = await h.client.post(f"{base}/test-runs", json={}, headers=headers)
    assert busy.json()["code"] == "run_in_progress"

    # Other queued runs (from other tests) are processed too; keep going until ours is done.
    for _ in range(20):
        if not await run_once(app_sessions, scripted(), None):
            break
    detail = (await h.client.get(f"{base}/test-runs/{run.json()['id']}")).json()
    assert detail["status"] in ("passed", "failed") and detail["total"] == len(names) + 1
    by_name = {r["name"]: r for r in detail["results"]}
    booking = by_name["Table reservation"]
    assert booking["passed"], booking["checks"]
    assert {"name": "create_reservation", "outcome": "ok"} in booking["tools"]
    assert booking["lines"][1] == {"role": "caller", "text": booking["lines"][1]["text"]}
    assert detail["input_tokens"] > 0
    listed = (await h.client.get(f"{base}/test-runs")).json()
    assert listed[0]["id"] == run.json()["id"]

    sid = custom.json()["id"]
    edited = await h.client.put(
        f"{base}/tests/{sid}",
        json={"name": "Renamed", "caller_lines": ["Hello?"], "expect": {}},
        headers=headers,
    )
    assert edited.json()["name"] == "Renamed"
    assert (await h.client.delete(f"{base}/tests/{sid}", headers=headers)).status_code == 204

    # Nothing real was touched: no bookings or caller messages were saved.
    org = uuid.UUID((await h.client.get("/api/v1/organizations/current")).json()["id"])
    async with tenant_transaction(app_sessions, org_id=org, user_id=None) as s:
        assert (await s.execute(text("SELECT count(*) FROM agents"))).scalar() == 1  # RLS on
        assert (await s.execute(text("SELECT count(*) FROM bookings"))).scalar() == 0
        assert (await s.execute(text("SELECT count(*) FROM caller_messages"))).scalar() == 0


async def test_another_business_cannot_see_or_run_the_tests(harness: Harness) -> None:
    h = harness
    headers = csrf(await signup(h, org="Owner Diner"))
    agent = (await h.client.post("/api/v1/agents", json={"name": "Desk"}, headers=headers)).json()
    await h.client.post(f"/api/v1/agents/{agent['id']}/tests/starters", headers=headers)
    h.client.cookies.clear()
    other = csrf(await signup(h, org="Other Diner"))
    base = f"/api/v1/agents/{agent['id']}"
    assert (await h.client.get(f"{base}/tests")).status_code == 404
    assert (await h.client.post(f"{base}/test-runs", json={}, headers=other)).status_code == 404
