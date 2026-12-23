"""Who can create an account, and what an account can do before its address is confirmed."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from api_harness import PASSWORD, Harness, csrf, make_harness, signup, unique_email
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.connections.models import PlatformSettings
from voice_platform.connections.service import Rules, may_sign_up, platform_rules
from voice_platform.shared.config import Environment, Settings

pytestmark = pytest.mark.integration

BOSS = "boss@platform.example"


@pytest.fixture
async def hosted(app_sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[Harness]:
    async def clean() -> None:
        async with app_sessions() as s, s.begin():
            await s.execute(
                text("UPDATE platform_settings SET signup = NULL, calls_at_once = NULL")
            )

    await clean()
    # Two-step sign-in for the operator has its own tests (test_two_step.py).
    gen = make_harness(
        app_sessions,
        app_env=Environment.PRODUCTION,
        operator_email=BOSS,
        operator_two_step="optional",
    )
    yield await gen.__anext__()
    await gen.aclose()
    await clean()


async def _operator(h: Harness) -> dict[str, str]:
    """Signed in as the operator with a confirmed address, whether or not an earlier test made
    the account."""
    h.client.cookies.clear()
    made = await signup(h, BOSS, org="The Platform")
    if made.status_code != 201:
        made = await h.client.post("/api/v1/auth/login", json={"email": BOSS, "password": PASSWORD})
    headers = csrf(made)
    if not (await h.client.get("/api/v1/me")).json()["email_verified"]:
        await h.client.post("/api/v1/auth/verify-email/resend", headers=headers)
        token = h.mailer.last_token("verify_email")
        done = await h.client.post(
            "/api/v1/auth/verify-email", json={"token": token}, headers=headers
        )
        assert done.status_code == 204
    return headers


def test_who_may_sign_up() -> None:
    settings = Settings.model_construct(operator_email=BOSS)
    listed = Rules("listed", ("asha@cafe.example", "@bistro.example"), 0)
    closed = Rules("closed", ("asha@cafe.example",), 0)
    assert may_sign_up(listed, settings, " Asha@Cafe.example ")
    assert may_sign_up(listed, settings, "anyone@bistro.example")
    assert not may_sign_up(listed, settings, "anyone@cafe.example")
    assert not may_sign_up(listed, settings, "x@evil-bistro.example")
    assert not may_sign_up(listed, settings, "x@bistro.example.evil.com")
    assert not may_sign_up(closed, settings, "asha@cafe.example")
    assert may_sign_up(closed, settings, BOSS.upper())
    assert may_sign_up(Rules("open", (), 0), settings, "x@y.example")
    nobody = Settings.model_construct(operator_email="")
    assert not may_sign_up(closed, nobody, "")


async def test_a_hosted_platform_is_closed_until_its_operator_opens_it(hosted: Harness) -> None:
    h = hosted
    options = "/api/v1/auth/signup-options"
    assert (await h.client.get(options)).json() == {"signup": "closed"}
    stranger = unique_email()
    refused = await signup(h, stranger)
    assert refused.status_code == 403 and refused.json()["code"] == "signup_closed"

    boss = await _operator(h)
    url = "/api/v1/platform/settings"
    bad = await h.client.put(
        url,
        json={"signup": "listed", "signup_allowed": ["nonsense"], "calls_at_once": 0},
        headers=boss,
    )
    assert bad.status_code == 422
    saved = await h.client.put(
        url,
        json={"signup": "listed", "signup_allowed": [f" {stranger.upper()} "], "calls_at_once": 7},
        headers=boss,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["signup_allowed"] == [stranger] and saved.json()["calls_at_once"] == 7
    events = (await h.client.get("/api/v1/platform/events")).json()
    assert events[0]["action"] == "settings.saved" and events[0]["actor"] == BOSS

    h.client.cookies.clear()
    assert (await h.client.get(options)).json() == {"signup": "listed"}
    assert (await signup(h, unique_email())).status_code == 403
    assert (await signup(h, stranger)).status_code == 201


async def test_nothing_can_be_done_before_the_address_is_confirmed(hosted: Harness) -> None:
    h = hosted
    boss = await _operator(h)
    email = unique_email()
    await h.client.put(
        "/api/v1/platform/settings",
        json={"signup": "open", "signup_allowed": [], "calls_at_once": 0},
        headers=boss,
    )
    h.client.cookies.clear()
    headers = csrf(await signup(h, email))
    me = (await h.client.get("/api/v1/me")).json()
    assert me["must_confirm_email"] is True
    new_agent = {"name": "Desk", "template_key": "restaurant_receptionist"}
    refused = await h.client.post("/api/v1/agents", json=new_agent, headers=headers)
    assert refused.status_code == 403 and refused.json()["code"] == "email_not_confirmed"
    assert (await h.client.get("/api/v1/agents")).status_code == 200  # looking around is fine

    token = h.mailer.last_token("verify_email")
    await h.client.post("/api/v1/auth/verify-email", json={"token": token}, headers=headers)
    assert (await h.client.get("/api/v1/me")).json()["must_confirm_email"] is False
    made = await h.client.post("/api/v1/agents", json=new_agent, headers=headers)
    assert made.status_code == 201, made.text


async def test_an_invited_person_can_join_while_sign_up_is_closed(hosted: Harness) -> None:
    h = hosted
    boss = await _operator(h)
    email = unique_email()
    invited = await h.client.post(
        "/api/v1/organizations/current/invitations",
        json={"email": email, "role": "AGENT_MANAGER"},
        headers=boss,
    )
    assert invited.status_code == 201, invited.text
    token = h.mailer.last_token("invitation")
    body = {"password": PASSWORD, "full_name": "Asha", "invitation_token": token}
    h.client.cookies.clear()

    async def join(**changes: str) -> tuple[int, str]:
        r = await h.client.post("/api/v1/auth/signup", json={**body, "email": email, **changes})
        return r.status_code, r.json().get("code", "")

    assert await join(email=unique_email()) == (403, "wrong_account")
    assert await join(invitation_token=token[:-3] + "xyz") == (400, "invalid_invitation")
    assert await join(invitation_token="x" * 60) == (400, "invalid_invitation")
    h.limiter.counts.clear()
    assert await join() == (201, "")
    me = (await h.client.get("/api/v1/me")).json()
    assert me["role"] == "AGENT_MANAGER" and me["email_verified"] is True
    assert len(me["memberships"]) == 1  # no business of their own
    h.client.cookies.clear()
    assert await join(email=unique_email()) == (400, "invalid_invitation")  # used up


async def test_test_accounts_are_refused_on_the_internet_facing_api(
    app_sessions: async_sessionmaker[AsyncSession],
) -> None:
    email = unique_email()
    gen = make_harness(app_sessions)
    h = await gen.__anext__()
    assert (await signup(h, email)).status_code == 201
    await gen.aclose()

    domain = email.rpartition("@")[2]
    gen = make_harness(app_sessions, refused_email_domains=[domain])
    h = await gen.__anext__()
    login = {"email": email.upper(), "password": PASSWORD}
    answer = await h.client.post("/api/v1/auth/login", json=login)
    assert (answer.status_code, answer.json()["code"]) == (401, "invalid_credentials")
    assert (await signup(h, unique_email())).status_code == 403
    await gen.aclose()


async def test_open_sign_up_on_the_internet_has_to_be_chosen_there_too(
    app_sessions: async_sessionmaker[AsyncSession],
) -> None:
    def settings(signup: str, secret: SecretStr | None) -> Settings:
        return Settings.model_construct(signup=signup, web_proxy_secret=secret)

    secret = SecretStr("s" * 40)
    async with app_sessions() as s:  # never committed
        await s.merge(PlatformSettings(id=1, signup="open", signup_allowed=[]))
        await s.flush()
        assert (await platform_rules(s, settings("", None))).signup == "open"
        assert (await platform_rules(s, settings("", secret))).signup == "listed"
        assert (await platform_rules(s, settings("open", secret))).signup == "open"
        # What the operator chose on the page still closes it.
        await s.merge(PlatformSettings(id=1, signup="listed", signup_allowed=[]))
        await s.flush()
        assert (await platform_rules(s, settings("open", secret))).signup == "listed"


async def test_more_tries_when_the_settings_say_so(
    app_sessions: async_sessionmaker[AsyncSession],
) -> None:
    gen = make_harness(app_sessions, sign_in_tries_factor=2)
    h = await gen.__anext__()
    login = {"email": unique_email(), "password": PASSWORD}
    codes = [(await h.client.post("/api/v1/auth/login", json=login)).status_code for _ in range(21)]
    assert codes == [401] * 20 + [429]
    await gen.aclose()
