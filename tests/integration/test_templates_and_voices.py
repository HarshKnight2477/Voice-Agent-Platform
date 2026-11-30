"""Industry templates and the voice catalog used by the agent builder."""

from __future__ import annotations

import pytest
from api_harness import Harness, csrf, signup

from voice_platform.agents.templates import TEMPLATES

pytestmark = pytest.mark.integration


async def test_every_template_creates_an_agent_that_can_be_published(harness: Harness) -> None:
    h = harness
    headers = csrf(await signup(h, org="Template Clinic"))
    listed = (await h.client.get("/api/v1/agent-templates")).json()
    assert {t["key"] for t in listed} == set(TEMPLATES)
    assert len(listed) >= 11
    for t in listed:
        r = await h.client.post(
            "/api/v1/agents", json={"name": t["name"], "template_key": t["key"]}, headers=headers
        )
        assert r.status_code == 201, (t["key"], r.text)
        agent = r.json()
        v = await h.client.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=headers)
        assert v.status_code == 201, (t["key"], v.text)
        p = await h.client.post(
            f"/api/v1/agents/{agent['id']}/versions/{v.json()['id']}/publish", headers=headers
        )
        assert p.status_code == 200, (t["key"], p.text)
    health = next(t for t in listed if t["key"] == "healthcare_scheduler")
    assert health["suggested_knowledge"]


async def test_voice_catalog_and_preview(harness: Harness) -> None:
    h = harness
    headers = csrf(await signup(h, org="Voice Cafe"))
    voices = (await h.client.get("/api/v1/voices")).json()
    ids = {v["id"] for v in voices}
    assert "af_heart" in ids and any(v["languages"][0] == "hi" for v in voices)
    assert (
        await h.client.post("/api/v1/voices/not_a_voice/preview", json={}, headers=headers)
    ).status_code == 404
    long = await h.client.post(
        "/api/v1/voices/af_heart/preview", json={"text": "x" * 500}, headers=headers
    )
    assert long.status_code == 422
