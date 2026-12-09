"""Two-step sign-in through the API: turning it on, signing in with a code or a backup code,
wrong and reused codes, turning it off, and the operator who must have it when hosted."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from api_harness import (
    PASSWORD,
    TEST_MASTER_KEY,
    Harness,
    csrf,
    make_harness,
    signup,
    unique_email,
)
from httpx import Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.identity import two_step
from voice_platform.shared.config import Environment
from voice_platform.shared.crypto import SecretBox

pytestmark = pytest.mark.integration

URL = "/api/v1/auth/two-step"
BOX = SecretBox([TEST_MASTER_KEY])


def code(key: str, offset: int = 0) -> str:
    return two_step.code_for(key, two_step.step_at(datetime.now(UTC)) + offset)


async def forget_last_code(h: Harness, email: str) -> None:
    """Lets the test use the current code again (normally a code works once)."""
    async with h.sessions() as s, s.begin():
        await s.execute(
            text("UPDATE users SET two_step_last_step = NULL WHERE email = :e"), {"e": email}
        )


async def login(h: Harness, email: str) -> Response:
    h.client.cookies.clear()
    return await h.client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})


async def turn_on(h: Harness, email: str) -> tuple[str, list[str], dict[str, str]]:
    """Signed in as a new account with two-step sign-in on. Returns (key, backup codes, csrf)."""
    made = await signup(h, email)
    headers = csrf(made)
    started = await h.client.post(f"{URL}/start", json={"password": PASSWORD}, headers=headers)
    assert started.status_code == 200, started.text
    key = started.json()["key"]
    on = await h.client.post(f"{URL}/on", json={"code": code(key)}, headers=headers)
    assert on.status_code == 200, on.text
    return key, on.json()["backup_codes"], headers


async def second_step(h: Harness, first: Response, value: str) -> Response:
    return await h.client.post(
        "/api/v1/auth/second-step", json={"code": value}, headers=csrf(first)
    )


async def test_turning_it_on(harness: Harness) -> None:
    h, email = harness, unique_email()
    made = await signup(h, email)
    headers = csrf(made)
    assert (await h.client.get(URL)).json() == {"on": False, "since": None, "backup_codes_left": 0}

    # Another browser signed in with the password alone is signed out once it is on.
    other = await h.client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    other_cookie = other.cookies["vp_session"]
    h.client.cookies.set("vp_session", made.cookies["vp_session"])

    wrong = await h.client.post(f"{URL}/start", json={"password": "not-it-at-all"}, headers=headers)
    assert wrong.status_code == 401 and wrong.json()["code"] == "wrong_password"
    started = await h.client.post(f"{URL}/start", json={"password": PASSWORD}, headers=headers)
    key, link = started.json()["key"], started.json()["setup_link"]
    assert link.startswith("otpauth://totp/") and f"secret={key}" in link
    # Nothing changes before the first code.
    assert (await h.client.get(URL)).json()["on"] is False
    bad = await h.client.post(f"{URL}/on", json={"code": code(key, 5)}, headers=headers)
    assert bad.status_code == 401 and bad.json()["code"] == "wrong_code"

    on = await h.client.post(f"{URL}/on", json={"code": code(key)}, headers=headers)
    codes = on.json()["backup_codes"]
    assert len(codes) == 10 and len(set(codes)) == 10
    assert h.mailer.sent[-1].kind == "two_step_on" and h.mailer.sent[-1].to == email
    now = (await h.client.get(URL)).json()
    assert now["on"] is True and now["backup_codes_left"] == 10
    # This browser stays signed in; the other one is out.
    assert (await h.client.get("/api/v1/me")).status_code == 200
    h.client.cookies.set("vp_session", other_cookie)
    assert (await h.client.get("/api/v1/me")).status_code == 401
    # Starting again while it is on is refused.
    h.client.cookies.set("vp_session", made.cookies["vp_session"])
    again = await h.client.post(f"{URL}/start", json={"password": PASSWORD}, headers=headers)
    assert again.status_code == 409

    # Only the key's encrypted form is stored.
    async with h.sessions() as s:
        stored = await s.scalar(
            text("SELECT two_step_key FROM users WHERE email = :e"), {"e": email}
        )
    assert key not in stored and BOX.decrypt(stored) == key


async def test_signing_in_needs_the_code(harness: Harness) -> None:
    h, email = harness, unique_email()
    key, _, _ = await turn_on(h, email)

    first = await login(h, email)
    assert first.status_code == 200 and first.json()["needs_code"] is True
    # The password alone opens nothing.
    assert (await h.client.get("/api/v1/me")).status_code == 401
    assert (await h.client.get("/api/v1/auth/sessions")).status_code == 401
    # The code needs the request-forgery token too.
    no_csrf = await h.client.post("/api/v1/auth/second-step", json={"code": code(key, 1)})
    assert no_csrf.status_code == 403
    wrong = await second_step(h, first, "123456" if code(key, 1) != "123456" else "654321")
    assert wrong.status_code == 401 and wrong.json()["code"] == "wrong_code"

    # The code used to turn it on can't be used again.
    reused = await second_step(h, first, code(key))
    assert reused.status_code == 401
    done = await second_step(h, first, code(key, 1))
    assert done.status_code == 200, done.text
    assert done.json()["backup_codes_left"] is None
    me = await h.client.get("/api/v1/me")
    assert me.status_code == 200 and me.json()["email"] == email
    # The waiting session is gone; the new one has its own token.
    assert done.cookies["vp_session"] != first.cookies["vp_session"]
    # Listed: the browser that turned it on, and this one; not the one waiting for a code.
    sessions = (await h.client.get("/api/v1/auth/sessions")).json()
    assert len(sessions) == 2
    # The same code doesn't sign anybody else in.
    second = await login(h, email)
    assert (await second_step(h, second, code(key, 1))).status_code == 401


async def test_backup_codes(harness: Harness) -> None:
    h, email = harness, unique_email()
    key, codes, _ = await turn_on(h, email)

    first = await login(h, email)
    used = await second_step(h, first, f"  {codes[0].upper()} ")
    assert used.status_code == 200 and used.json()["backup_codes_left"] == 9
    assert h.mailer.sent[-1].kind == "backup_code_used"
    again = await login(h, email)
    assert (await second_step(h, again, codes[0])).status_code == 401

    # New codes: the old ones stop working.
    headers = csrf(used)
    h.client.cookies.set("vp_session", used.cookies["vp_session"])
    await forget_last_code(h, email)
    fresh = await h.client.post(f"{URL}/backup-codes", json={"code": code(key)}, headers=headers)
    assert fresh.status_code == 200
    new = fresh.json()["backup_codes"]
    assert not set(new) & set(codes)
    attempt = await login(h, email)
    assert (await second_step(h, attempt, codes[1])).status_code == 401
    assert (await second_step(h, attempt, new[1])).status_code == 200


async def test_five_wrong_codes_need_the_password_again(harness: Harness) -> None:
    h, email = harness, unique_email()
    key, _, _ = await turn_on(h, email)
    right = code(key, 1)
    wrong = "000000" if right != "000000" else "111111"
    first = await login(h, email)
    for _ in range(4):
        assert (await second_step(h, first, wrong)).json()["code"] == "wrong_code"
    assert (await second_step(h, first, wrong)).json()["code"] == "too_many_tries"
    late = await second_step(h, first, right)
    assert late.status_code == 401 and late.json()["code"] == "sign_in_again"
    # A new sign-in with the password works.
    fresh = await login(h, email)
    assert (await second_step(h, fresh, right)).status_code == 200


async def test_the_code_must_come_within_five_minutes(harness: Harness) -> None:
    h, email = harness, unique_email()
    key, _, _ = await turn_on(h, email)
    first = await login(h, email)
    async with h.sessions() as s, s.begin():
        await s.execute(
            text(
                "UPDATE user_sessions SET expires_at = now() - interval '1 second' "
                "WHERE needs_code AND revoked_at IS NULL"
            )
        )
    late = await second_step(h, first, code(key, 1))
    assert late.status_code == 401 and late.json()["code"] == "sign_in_again"


async def test_turning_it_off_needs_password_and_code(harness: Harness) -> None:
    h, email = harness, unique_email()
    key, codes, headers = await turn_on(h, email)
    off = f"{URL}/off"
    no_pw = await h.client.post(
        off, json={"password": "wrong-password-1", "code": code(key, 1)}, headers=headers
    )
    assert no_pw.status_code == 401 and no_pw.json()["code"] == "wrong_password"
    no_code = await h.client.post(
        off, json={"password": PASSWORD, "code": "999999"}, headers=headers
    )
    assert no_code.status_code == 401 and no_code.json()["code"] == "wrong_code"
    done = await h.client.post(off, json={"password": PASSWORD, "code": codes[3]}, headers=headers)
    assert done.status_code == 204
    assert h.mailer.sent[-1].kind == "two_step_off"
    assert (await h.client.get(URL)).json()["on"] is False
    plain = await login(h, email)
    assert plain.json()["needs_code"] is False
    assert (await h.client.get("/api/v1/me")).status_code == 200


async def test_the_cli_can_switch_it_off(harness: Harness) -> None:
    h, email = harness, unique_email()
    await turn_on(h, email)
    assert await two_step.switch_off_for(h.sessions, email.upper())
    assert not await two_step.switch_off_for(h.sessions, email)
    assert not await two_step.switch_off_for(h.sessions, "nobody@example.com")
    # Signed out everywhere, and the password alone works again.
    assert (await h.client.get("/api/v1/me")).status_code == 401
    assert (await login(h, email)).json()["needs_code"] is False


@pytest.fixture
async def hosted(
    app_sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[Harness, str]]:
    async def clean() -> None:
        async with app_sessions() as s, s.begin():
            await s.execute(
                text("UPDATE platform_settings SET signup = NULL, calls_at_once = NULL")
            )

    await clean()
    boss = unique_email()
    gen = make_harness(app_sessions, app_env=Environment.PRODUCTION, operator_email=boss)
    yield await gen.__anext__(), boss
    await gen.aclose()
    await clean()


async def test_a_hosted_operator_needs_it(hosted: tuple[Harness, str]) -> None:
    h, boss = hosted
    made = await signup(h, boss, org="The Platform")
    headers = csrf(made)
    await h.client.post("/api/v1/auth/verify-email/resend", headers=headers)
    token = h.mailer.last_token("verify_email")
    await h.client.post("/api/v1/auth/verify-email", json={"token": token}, headers=headers)
    assert (await h.client.get("/api/v1/me")).json()["is_operator"] is True

    rules = {"signup": "closed", "signup_allowed": [], "calls_at_once": 0}
    url = "/api/v1/platform/settings"
    # Looking is fine; changing needs two-step sign-in.
    assert (await h.client.get(url)).status_code == 200
    refused = await h.client.put(url, json=rules, headers=headers)
    assert refused.status_code == 403 and refused.json()["code"] == "two_step_required"

    started = await h.client.post(f"{URL}/start", json={"password": PASSWORD}, headers=headers)
    key = started.json()["key"]
    await h.client.post(f"{URL}/on", json={"code": code(key)}, headers=headers)
    allowed = await h.client.put(url, json=rules, headers=headers)
    assert allowed.status_code == 200, allowed.text
