"""Security sweep over every API route, read from the app itself.

- Every route needs a signed-in user, except a short public list.
- Every state-changing route needs the CSRF header.
- Every route that needs a permission refuses every role without it, and only those.
- The platform's own settings are only for its operator, whatever role somebody has.
- One business can never read, change or delete another's data, through any route.
- Every table that holds a business's data is protected by row-level security.

A new endpoint is covered automatically, or fails here until it is classified.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from api_harness import PASSWORD, Harness, csrf, make_harness, signup, unique_email
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from httpx import Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from voice_platform.api.dependencies import current_session, operator_session
from voice_platform.api.main import build_routes
from voice_platform.calls.models import CallerMessage
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.models import Booking
from voice_platform.providers.telephony.livekit_provider import LiveKitProvider
from voice_platform.shared.config import get_settings
from voice_platform.tenancy.permissions import ROLE_PERMISSIONS, Permission, Role

pytestmark = pytest.mark.integration

PUBLIC = {
    ("GET", "/health/live"),
    ("GET", "/health/ready"),
    ("POST", "/api/v1/auth/signup"),
    ("POST", "/api/v1/auth/login"),
    ("GET", "/api/v1/auth/signup-options"),
    ("POST", "/api/v1/auth/password-reset/request"),
    ("POST", "/api/v1/auth/password-reset/confirm"),
    # Needs the session from a right password, which nothing else accepts (test_two_step.py).
    ("POST", "/api/v1/auth/second-step"),
}

# Signed in, but open to any member whatever their role: about the person, not the business,
# or the shared voice catalog.
ANY_MEMBER = {
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/switch-organization"),
    ("GET", "/api/v1/auth/sessions"),
    ("DELETE", "/api/v1/auth/sessions/{session_id}"),
    ("POST", "/api/v1/auth/verify-email"),
    ("POST", "/api/v1/auth/verify-email/resend"),
    ("GET", "/api/v1/auth/two-step"),
    ("POST", "/api/v1/auth/two-step/start"),
    ("POST", "/api/v1/auth/two-step/on"),
    ("POST", "/api/v1/auth/two-step/off"),
    ("POST", "/api/v1/auth/two-step/backup-codes"),
    ("GET", "/api/v1/me"),
    ("POST", "/api/v1/invitations/accept"),
}


@dataclass(frozen=True)
class RouteInfo:
    method: str
    path: str
    signed_in: bool
    operator: bool  # only for whoever runs the platform
    permissions: frozenset[Permission]

    @property
    def key(self) -> tuple[str, str]:
        return (self.method, self.path)

    @property
    def params(self) -> list[str]:
        return re.findall(r"{(\w+)}", self.path)


def _walk(dep: Dependant) -> Iterator[Any]:
    for sub in dep.dependencies:
        if sub.call is not None:
            yield sub.call
        yield from _walk(sub)


def _routes() -> list[RouteInfo]:
    app = FastAPI()
    build_routes(app)

    def api_routes(routes: list[Any]) -> Iterator[APIRoute]:
        for r in routes:
            if isinstance(r, APIRoute):
                yield r
            elif hasattr(r, "original_router"):
                yield from api_routes(r.original_router.routes)
            elif hasattr(r, "routes"):
                yield from api_routes(r.routes)

    found: list[RouteInfo] = []
    for route in api_routes(app.routes):
        calls = list(_walk(route.dependant))
        perms = {
            cell.cell_contents
            for call in calls
            for cell in (getattr(call, "__closure__", None) or ())
            if isinstance(cell.cell_contents, Permission)
        }
        for method in sorted(route.methods):
            found.append(
                RouteInfo(
                    method,
                    route.path,
                    current_session in calls,
                    operator_session in calls,
                    frozenset(perms),
                )
            )
    return found


ROUTES = _routes()


def _fill(path: str, ids: dict[str, str]) -> str:
    return re.sub(r"{(\w+)}", lambda m: ids.get(m.group(1), str(uuid.uuid4())), path)


async def _send(
    h: Harness, route: RouteInfo, url: str, headers: dict[str, str], body: Any = None
) -> Response:
    if route.method in ("GET", "DELETE"):
        return await h.client.request(route.method, url, headers=headers)
    if route.key == UPLOAD:
        files = {"file": ("menu.txt", b"Dosa 120", "text/plain")}
        return await h.client.post(url, files=files, headers=headers)
    return await h.client.request(route.method, url, json=body or {}, headers=headers)


UPLOAD = ("POST", "/api/v1/knowledge-bases/{kb_id}/documents")


# ---------------------------------------------------------------- the route table itself


def test_the_sweep_sees_every_route() -> None:
    assert len(ROUTES) >= 99
    assert {r.key for r in ROUTES} >= PUBLIC | ANY_MEMBER


def test_every_route_is_public_signed_in_or_permission_checked() -> None:
    unclassified = [
        r.key
        for r in ROUTES
        if r.key not in PUBLIC
        and not (r.signed_in and (r.permissions or r.operator or r.key in ANY_MEMBER))
    ]
    # The platform's own settings are for its operator only, all of them.
    assert {r.path.startswith("/api/v1/platform/") == r.operator for r in ROUTES} == {True}
    assert unclassified == [], "classify these routes: public, any member, or a permission"
    # Public routes really are public, and none of them checks a permission.
    assert all(not r.permissions for r in ROUTES if r.key in PUBLIC)


# ---------------------------------------------------------------- live requests


async def test_signed_out_requests_are_refused_everywhere(harness: Harness) -> None:
    h = harness
    h.client.cookies.clear()
    wrong = {}
    for route in ROUTES:
        if route.key in PUBLIC:
            continue
        resp = await _send(h, route, _fill(route.path, {"voice_id": "v"}), {})
        if resp.status_code != 401:
            wrong[route.key] = resp.status_code
    assert wrong == {}


async def test_state_changes_without_the_csrf_header_are_refused(harness: Harness) -> None:
    h = harness
    await signup(h, org="Csrf Cafe")  # signed in, but no CSRF header is sent below
    wrong = {}
    for route in ROUTES:
        if route.key in PUBLIC or route.method == "GET":
            continue
        resp = await _send(h, route, _fill(route.path, {"voice_id": "v"}), {})
        if resp.status_code != 403 or resp.json().get("code") != "csrf_failed":
            wrong[route.key] = resp.status_code
    assert wrong == {}


async def _login(h: Harness, email: str) -> dict[str, str]:
    h.client.cookies.clear()
    resp = await h.client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return csrf(resp)


async def test_each_role_gets_exactly_its_permissions(harness: Harness) -> None:
    h = harness
    owner_email = unique_email()
    owner = csrf(await signup(h, owner_email, org="Roles Cafe"))
    member_email = unique_email()
    invited = await h.client.post(
        "/api/v1/organizations/current/invitations",
        json={"email": member_email, "role": "VIEWER"},
        headers=owner,
    )
    assert invited.status_code == 201, invited.text
    token = h.mailer.last_token("invitation")
    h.client.cookies.clear()
    joined = await signup(h, member_email, org="Member's Own")
    member_id = joined.json()["user_id"]
    accepted = await h.client.post(
        "/api/v1/invitations/accept", json={"token": token}, headers=csrf(joined)
    )
    assert accepted.status_code == 200, accepted.text
    org_id = accepted.json()["organization_id"]

    checked = [r for r in ROUTES if r.permissions]
    wrong: dict[str, list[tuple[str, str, int]]] = {}
    for role in Role:
        if role is Role.OWNER:
            continue  # only one owner here; the owner has every permission by definition
        owner = await _login(h, owner_email)
        changed = await h.client.patch(
            f"/api/v1/organizations/current/members/{member_id}",
            json={"role": role.value},
            headers=owner,
        )
        assert changed.status_code == 200, changed.text
        headers = await _login(h, member_email)
        sw = await h.client.post(
            "/api/v1/auth/switch-organization", json={"organization_id": org_id}, headers=headers
        )
        headers = csrf(sw)
        allowed = ROLE_PERMISSIONS[role]
        for route in checked:
            if route.key == ("DELETE", "/api/v1/organizations/current/members/{user_id}"):
                continue  # would remove the test member; covered by the team tests
            resp = await _send(h, route, _fill(route.path, {"voice_id": "v"}), headers)
            refused = resp.status_code == 403 and resp.json().get("code") == "forbidden"
            should_refuse = not route.permissions <= allowed
            if refused != should_refuse:
                wrong.setdefault(role.value, []).append(
                    (route.method, route.path, resp.status_code)
                )
    assert wrong == {}


async def test_only_the_operator_reaches_the_platform_settings(
    app_sessions: async_sessionmaker[AsyncSession],
) -> None:
    boss = unique_email()
    gen = make_harness(app_sessions, operator_email=boss.upper())
    h = await gen.__anext__()
    routes = [r for r in ROUTES if r.operator]
    assert len(routes) >= 10

    async def refused(headers: dict[str, str]) -> set[int]:
        # Without a body: somebody who is let in gets 422 at most, and nothing is changed.
        return {
            (await _send(h, r, _fill(r.path, {"job": "think"}), headers)).status_code
            for r in routes
        }

    owner = csrf(await signup(h, org="Ambitious Cafe"))
    confirm = "/api/v1/auth/verify-email"
    token = h.mailer.last_token("verify_email")
    assert (await h.client.post(confirm, json={"token": token}, headers=owner)).status_code == 204
    assert await refused(owner) == {403}  # the owner of a business, with a confirmed address
    assert (await h.client.get("/api/v1/me")).json()["is_operator"] is False

    h.client.cookies.clear()
    claimed = csrf(await signup(h, boss, org="Claims To Be The Boss"))
    assert await refused(claimed) == {403}  # the right address, but not confirmed
    assert (await h.client.get("/api/v1/me")).json()["is_operator"] is False

    token = h.mailer.last_token("verify_email")
    assert (await h.client.post(confirm, json={"token": token}, headers=claimed)).status_code == 204
    assert (await h.client.get("/api/v1/me")).json()["is_operator"] is True
    assert 403 not in await refused(claimed)
    await gen.aclose()


# ---------------------------------------------------------------- one business vs another


@pytest.fixture
async def h(app_sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[Harness]:
    """Phone numbers on a fake media server; test calls get real LiveKit tokens."""
    from test_telephony_api import FakeTelephony

    class Telephony(FakeTelephony):
        def issue_web_join(self, **kwargs: Any) -> Any:
            return LiveKitProvider(get_settings()).issue_web_join(**kwargs)

    gen = make_harness(app_sessions, telephony=Telephony())
    harness = await gen.__anext__()
    yield harness
    await gen.aclose()


async def _business_with_everything(
    h: Harness,
) -> tuple[str, dict[str, str], dict[tuple[str, str], Any]]:
    """A business with one of every kind of record. Returns (email, ids, valid request bodies
    for its records, so a refusal can't be a mere validation error)."""
    email = unique_email()
    resp = await signup(h, email, org="Victim Bistro")
    headers = csrf(resp)
    org_id = uuid.UUID(resp.json()["organization_id"])
    user_id = resp.json()["user_id"]
    post = h.client.post

    agent = (
        await post(
            "/api/v1/agents",
            json={"name": "Desk", "template_key": "restaurant_receptionist"},
            headers=headers,
        )
    ).json()["id"]
    version = (await post(f"/api/v1/agents/{agent}/versions", json={}, headers=headers)).json()
    assert (
        await post(f"/api/v1/agents/{agent}/versions/{version['id']}/publish", headers=headers)
    ).status_code == 200
    scenario = (await post(f"/api/v1/agents/{agent}/tests/starters", headers=headers)).json()[
        "added"
    ][0]["id"]
    run = (await post(f"/api/v1/agents/{agent}/test-runs", json={}, headers=headers)).json()["id"]
    call = (await post(f"/api/v1/agents/{agent}/test-calls", json={}, headers=headers)).json()[
        "call_id"
    ]
    kb = (await post("/api/v1/knowledge-bases", json={"name": "Menu"}, headers=headers)).json()[
        "id"
    ]
    doc = (
        await post(
            f"/api/v1/knowledge-bases/{kb}/documents/text",
            json={"title": "Hours", "text": "Open 9 to 5."},
            headers=headers,
        )
    ).json()["id"]
    carrier = (
        await post(
            "/api/v1/carriers",
            json={
                "name": "Trunk",
                "provider": "vobiz",
                "auth_username": "bistro",
                "auth_password": "s3cret-trunk-pass",
            },
            headers=headers,
        )
    ).json()["id"]
    number = await post(
        "/api/v1/phone-numbers",
        json={"carrier_id": carrier, "e164": "+919812345678", "label": "Main", "agent_id": agent},
        headers=headers,
    )
    assert number.status_code == 201, number.text
    integration = (
        await post("/api/v1/integrations", json={"provider": "native_calendar"}, headers=headers)
    ).json()["id"]
    invitation = (
        await post(
            "/api/v1/organizations/current/invitations",
            json={"email": unique_email(), "role": "VIEWER"},
            headers=headers,
        )
    ).json()["id"]
    session_id = (await h.client.get("/api/v1/auth/sessions")).json()[0]["id"]

    draft = (await h.client.get(f"/api/v1/agents/{agent}/configuration")).json()
    scenario_body = {
        "name": "Sneaky",
        "caller_lines": ["Hello"],
        "expect": {"outcome": "answered"},
    }
    bodies = {
        ("PATCH", "/api/v1/organizations/current/members/{user_id}"): {"role": "VIEWER"},
        ("PATCH", "/api/v1/agents/{agent_id}"): {"name": "Taken over"},
        ("PUT", "/api/v1/agents/{agent_id}/configuration"): draft,
        ("POST", "/api/v1/agents/{agent_id}/rollback"): {"version_id": version["id"]},
        ("POST", "/api/v1/agents/{agent_id}/tests"): scenario_body,
        ("PUT", "/api/v1/agents/{agent_id}/tests/{scenario_id}"): scenario_body,
        ("POST", "/api/v1/knowledge-bases/{kb_id}/documents/url"): {
            "url": "https://example.com/menu"
        },
        ("POST", "/api/v1/knowledge-bases/{kb_id}/documents/text"): {
            "title": "Planted",
            "text": "Planted text.",
        },
        ("POST", "/api/v1/knowledge-bases/{kb_id}/search"): {"question": "opening hours"},
        ("PATCH", "/api/v1/messages/{message_id}"): {"status": "done"},
        ("POST", "/api/v1/bookings/{booking_id}/move"): {
            "day": "2027-03-01",
            "at": "10:00",
            "minutes": 30,
            "timezone": "UTC",
        },
    }

    starts = datetime.now(UTC) + timedelta(days=2)
    async with tenant_transaction(h.sessions, org_id=org_id, user_id=uuid.UUID(user_id)) as s:
        booking = Booking(
            organization_id=org_id,
            reference="SWEEP1",
            starts_at=starts,
            ends_at=starts + timedelta(hours=1),
            customer_name="Asha",
            idempotency_key=uuid.uuid4().hex,
        )
        s.add(booking)
        await s.flush()
        booking_id = str(booking.id)
        message = CallerMessage(
            organization_id=org_id,
            call_id=uuid.UUID(call),
            caller_name="Asha",
            callback_number="+919812345678",
            message="Call me back",
            idempotency_key=uuid.uuid4().hex,
        )
        s.add(message)
        await s.flush()
        message_id = str(message.id)

    ids = {
        "agent_id": agent,
        "version_id": version["id"],
        "scenario_id": scenario,
        "run_id": run,
        "call_id": call,
        "kb_id": kb,
        "doc_id": doc,
        "carrier_id": carrier,
        "number_id": number.json()["id"],
        "integration_id": integration,
        "invitation_id": invitation,
        "booking_id": booking_id,
        "message_id": message_id,
        "session_id": session_id,
        "user_id": user_id,
    }
    return email, ids, bodies


async def test_another_business_cannot_reach_anything(h: Harness) -> None:
    victim_email, ids, bodies = await _business_with_everything(h)
    h.limiter.counts.clear()

    h.client.cookies.clear()
    headers = csrf(await signup(h, org="Nosy Neighbour"))

    # Every route that names a record, given the other business's ids.
    succeeded, crashed, tried = {}, {}, 0
    for route in ROUTES:
        if not route.params or route.key in PUBLIC or not set(route.params) <= set(ids):
            continue
        tried += 1
        resp = await _send(h, route, _fill(route.path, ids), headers, bodies.get(route.key))
        if resp.status_code < 400 or resp.status_code == 422:
            succeeded[route.key] = resp.status_code
        elif resp.status_code >= 500:
            crashed[route.key] = resp.status_code
    assert tried >= 45, tried
    # 422 counts as a failure here: the bodies above are valid, so only "not found" (or a
    # refusal) proves the record was out of reach.
    assert succeeded == {}, "another business reached these records"
    assert crashed == {}

    # No list, search or filter shows any of the other business's ids.
    filters = "&".join(f"{k}={v}" for k, v in ids.items())
    leaks = {}
    for route in ROUTES:
        if route.method != "GET" or route.params or route.key in PUBLIC:
            continue
        for url in (route.path, f"{route.path}?{filters}"):
            body = (await h.client.get(url, headers=headers)).text
            found = [k for k, v in ids.items() if k != "session_id" and v in body]
            if found:
                leaks[url[:60]] = found
    assert leaks == {}

    # The other business's records are all still there, unchanged.
    await _login(h, victim_email)
    get = h.client.get
    for url in (
        f"/api/v1/agents/{ids['agent_id']}",
        f"/api/v1/agents/{ids['agent_id']}/versions/{ids['version_id']}",
        f"/api/v1/agents/{ids['agent_id']}/test-runs/{ids['run_id']}",
        f"/api/v1/calls/{ids['call_id']}",
        f"/api/v1/knowledge-bases/{ids['kb_id']}",
        f"/api/v1/knowledge-documents/{ids['doc_id']}",
        f"/api/v1/phone-numbers/{ids['number_id']}",
    ):
        assert (await get(url)).status_code == 200, url
    lists = {
        "scenario_id": f"/api/v1/agents/{ids['agent_id']}/tests",
        "carrier_id": "/api/v1/carriers",
        "integration_id": "/api/v1/integrations",
        "invitation_id": "/api/v1/organizations/current/invitations",
        "booking_id": "/api/v1/bookings",
        "message_id": "/api/v1/messages?status=new",
        "session_id": "/api/v1/auth/sessions",
    }
    for key, url in lists.items():
        assert ids[key] in (await get(url)).text, key
    assert '"cancelled"' not in (await get("/api/v1/bookings")).text
    agent = (await get(f"/api/v1/agents/{ids['agent_id']}")).json()
    assert agent["name"] == "Desk"


# ---------------------------------------------------------------- the database

# Work queues hold ids only and are read across businesses by the background runners, which
# then do the work inside the record's own business context. No endpoint reads them.
QUEUE_TABLES = {
    "knowledge_jobs",
    "agent_test_jobs",
    "open_calls",
    "usage_checks",
    "call_alerts",
    "retention_checks",
}


async def test_every_business_table_has_row_level_security(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    """
                    SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind = 'r'
                      AND EXISTS (SELECT 1 FROM information_schema.columns col
                                  WHERE col.table_schema = 'public'
                                    AND col.table_name = c.relname
                                    AND col.column_name = 'organization_id')
                    """
                )
            )
        ).all()
    assert len(rows) > 10
    unprotected = {name for name, enabled, forced in rows if not (enabled and forced)}
    assert unprotected == QUEUE_TABLES
