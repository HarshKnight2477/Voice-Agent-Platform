"""What one business can use up outside calls, and what protects the operator's page."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from api_harness import PASSWORD, Harness, csrf, make_harness, signup, unique_email
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_signup_rules import BOSS, _operator, hosted
from test_usage_limits import Business, biz, h

from voice_platform.calls.service import CallSetupError
from voice_platform.connections.online import OnlineService
from voice_platform.connections.service import Services
from voice_platform.identity.models import UserSession
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.runtime.llm import Usage
from voice_platform.shared.config import get_settings
from voice_platform.usage.limits import Limits, lines_in_use
from voice_platform.usage.models import OtherCost
from voice_platform.usage.spending import Spending

__all__ = ["biz", "h", "hosted"]  # fixtures
pytestmark = pytest.mark.integration


class Connected:
    """A model and a voice with typed-in prices: $2 per million input tokens, $10 per million
    characters."""

    async def current(self) -> Services:
        def service(job: str, prices: dict[str, float]) -> OnlineService:
            return OnlineService(
                job,  # type: ignore[arg-type]
                "custom",
                "openai",
                "m",
                "https://x.test/v1",
                SecretStr("k"),
                {"prices": prices},
            )

        think = {"llm_input_tokens": 2.0, "llm_output_tokens": 8.0}
        return Services(
            think=service("think", think), speak=service("speak", {"tts_characters": 0.01})
        )


# ---------------------------------------------------------------- spending outside calls


async def test_tests_and_samples_count_towards_the_month(biz: Business) -> None:
    spending = Spending(biz.h.sessions, Connected(), get_settings())  # type: ignore[arg-type]
    await spending.add(biz.org_id, "agent_test", thought={"fast": Usage(1_000_000, 0)})
    await spending.add(biz.org_id, "voice_sample", spoken_characters=100_000)
    await spending.add(biz.org_id, "voice_sample", spoken_characters=0)  # nothing to count
    async with tenant_transaction(biz.h.sessions, org_id=biz.org_id, user_id=None) as s:
        rows = {r.what: r.cost_usd for r in await s.scalars(select(OtherCost))}
    assert rows == {"agent_test": Decimal(2), "voice_sample": Decimal(1)}
    assert (await biz.usage())["allowance_used"] == pytest.approx(0.3)  # $3 of $10

    await spending.add(biz.org_id, "agent_test", thought={"fast": Usage(4_000_000, 0)})
    assert (await biz.usage())["allowance_used_up"] is True
    question = {"agent_id": biz.agent_id, "question": "Are you open?"}
    for refused in (
        await biz.start_test(),
        await biz.h.client.post("/api/v1/knowledge/test", json=question, headers=biz.headers),
    ):
        assert refused.status_code == 402, refused.text

    async with biz.h.sessions() as s:  # the app can't make it unhappen
        with pytest.raises(DBAPIError, match="permission denied"):
            await s.execute(text("DELETE FROM other_costs"))


async def test_failing_to_count_never_breaks_the_work(biz: Business) -> None:
    class Broken:
        async def current(self) -> Services:
            raise RuntimeError("database away")

    spending = Spending(biz.h.sessions, Broken(), get_settings())  # type: ignore[arg-type]
    await spending.add(biz.org_id, "agent_test", thought={"fast": Usage(1, 1)})


# ---------------------------------------------------------------- calls over all businesses


async def test_the_platform_has_a_limit_over_all_businesses(biz: Business) -> None:
    async with biz.h.sessions() as s:
        already = await lines_in_use(s, None)
    limits = Limits(calls_at_once=1000, calls_at_once_total=already + 2)
    first = await biz.ring(limits)
    await biz.ring(limits)
    with pytest.raises(CallSetupError) as busy:
        await biz.ring(limits)
    assert busy.value.code == "lines_busy"
    await biz.hang_up(first.call_id)
    await biz.ring(limits)


# ---------------------------------------------------------------- documents


async def test_documents_are_limited(
    app_sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    gen = make_harness(
        app_sessions,
        knowledge_dir=str(tmp_path),
        knowledge_max_documents=2,
        knowledge_max_total_mb=1,
    )
    h = await gen.__anext__()

    async def add(kb: str, headers: dict[str, str], words: str) -> tuple[int, str]:
        r = await h.client.post(
            f"/api/v1/knowledge-bases/{kb}/documents",
            files={"file": ("menu.txt", words)},
            headers=headers,
        )
        return r.status_code, r.json().get("code", r.json().get("id"))

    async def start() -> tuple[str, dict[str, str]]:
        headers = csrf(await signup(h, unique_email()))
        r = await h.client.post("/api/v1/knowledge-bases", json={"name": "Menu"}, headers=headers)
        return str(r.json()["id"]), headers

    kb, headers = await start()
    _, first = await add(kb, headers, "Dosa 120 rupees")
    assert (await add(kb, headers, "Idli 60 rupees"))[0] == 202
    assert await add(kb, headers, "Vada 50 rupees") == (409, "storage_full")
    r = await h.client.delete(f"/api/v1/knowledge-documents/{first}", headers=headers)
    assert r.status_code == 204
    assert (await add(kb, headers, "Vada 50 rupees"))[0] == 202  # room again

    kb, headers = await start()  # another business has its own room
    assert (await add(kb, headers, "a " * 400_000))[0] == 202
    assert await add(kb, headers, "b " * 400_000) == (409, "storage_full")
    await gen.aclose()


async def test_what_costs_money_is_limited_per_hour(biz: Business) -> None:
    c, org = biz.h.client, biz.org_id
    kb = (
        await c.post("/api/v1/knowledge-bases", json={"name": "Menu"}, headers=biz.headers)
    ).json()
    base = f"/api/v1/knowledge-bases/{kb['id']}"
    for key, path, body in (
        (f"documents:{org}", f"{base}/documents/text", {"title": "Menu", "text": "Dosa"}),
        (f"search:{org}", f"{base}/search", {"question": "dosa"}),
        (
            f"answers:{org}",
            "/api/v1/knowledge/test",
            {"agent_id": biz.agent_id, "question": "Open?"},
        ),
        (f"test_runs:{org}", f"/api/v1/agents/{biz.agent_id}/test-runs", {}),
    ):
        biz.h.limiter.counts[key] = 1000
        r = await c.post(path, json=body, headers=biz.headers)
        assert r.status_code == 429, f"{path}: {r.status_code} {r.text}"


# ---------------------------------------------------------------- the operator


async def test_the_operator_hears_about_changes_and_must_have_signed_in_today(
    hosted: Harness,
) -> None:
    headers = await _operator(hosted)
    body = {"signup": "closed", "signup_allowed": [], "calls_at_once": 0}

    async def save() -> tuple[int, str | None]:
        r = await hosted.client.put("/api/v1/platform/settings", json=body, headers=headers)
        return r.status_code, r.json().get("code")

    def warnings() -> list[str]:
        return [e.to for e in hosted.mailer.sent if e.kind == "platform_changed"]

    assert (await save())[0] == 200
    assert (await save())[0] == 200
    assert warnings() == [BOSS]  # one email for a few changes in a row

    me = uuid.UUID((await hosted.client.get("/api/v1/me")).json()["user_id"])
    async with hosted.sessions() as s, s.begin():
        await s.execute(
            update(UserSession)
            .where(UserSession.user_id == me)
            .values(created_at=datetime.now(UTC) - timedelta(hours=13))
        )
    assert await save() == (403, "sign_in_again")
    assert (await hosted.client.get("/api/v1/platform/settings")).status_code == 200

    # Switching to another business is not signing in.
    org = (await hosted.client.get("/api/v1/organizations/current")).json()["id"]
    r = await hosted.client.post(
        "/api/v1/auth/switch-organization", json={"organization_id": org}, headers=headers
    )
    assert r.status_code == 200, r.text
    headers = csrf(r)
    assert await save() == (403, "sign_in_again")

    r = await hosted.client.post("/api/v1/auth/login", json={"email": BOSS, "password": PASSWORD})
    headers = csrf(r)
    assert (await save())[0] == 200
