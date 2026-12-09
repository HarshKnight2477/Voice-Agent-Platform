"""Attack a rehearsal of the hosted setup on this PC, the way a stranger on the internet, a
customer, or somebody inside one container would.

Start the rehearsal first, with an empty database (deploy/rehearsal/compose.rehearsal.yaml) and
the mail catcher writing to .e2e/mail.log. Then: uv run python scripts/security_check.py

Only ever talks to https://localhost. Uses up that copy's hourly sign-up limit.
"""

from __future__ import annotations

import io
import re
import secrets
import socket
import ssl
import statistics
import subprocess
import sys
import time
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
MAIL = ROOT / ".e2e" / "mail.log"
SITE = "https://localhost"
API = "/api/v1"
OPERATOR, PASSWORD = "operator@example.com", "a-long-e2e-password-1"
MB = 1024**2

results: list[bool] = []


def check(what: str, ok: bool, detail: object = "") -> None:
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {what}{f': {detail}' if detail != '' else ''}", flush=True)


def browser(**kw: Any) -> httpx.Client:
    return httpx.Client(base_url=SITE, verify=False, timeout=60, **kw)  # noqa: S501


def emails() -> str:
    text = MAIL.read_text("utf-8", errors="replace").replace("\r\n", "\n")
    return text.replace("=\n", "").replace("=3D", "=")


def token_for(email: str) -> str:
    for _ in range(30):
        for mail in reversed(emails().split("----- email -----")):
            found = re.search(r"verify-email\?token=([\w-]+)", mail)
            if f"To: {email}" in mail and found:
                return found[1]
        time.sleep(0.5)
    raise SystemExit(f"no email for {email} in {MAIL}")


def sign_up(email: str) -> tuple[httpx.Client, httpx.Response]:
    c = browser()
    body = {"email": email, "password": PASSWORD, "full_name": "Test", "organization_name": "Test"}
    r = c.post(f"{API}/auth/signup", json=body)
    if r.is_success:
        c.headers["x-csrf-token"] = r.json()["csrf_token"]
    return c, r


def confirm(c: httpx.Client, email: str) -> None:
    c.post(f"{API}/auth/verify-email", json={"token": token_for(email)}).raise_for_status()


def in_container(service: str, *command: str) -> subprocess.CompletedProcess[str]:
    compose = ["docker", "compose", "-f", str(ROOT / "deploy" / "compose.yaml")]
    return subprocess.run(  # noqa: S603
        [*compose, "exec", "-T", service, *command], capture_output=True, encoding="utf-8"
    )


def pages() -> None:
    print("--- what a page allows")
    with browser() as c:
        first, second = (c.get("/sign-in") for _ in range(2))
        policy = first.headers.get("content-security-policy", "")
        nonces = re.findall(r"'nonce-([^']+)'", policy) or ["missing"]
        scripts = re.findall(r"<script\b[^>]*>", first.text)
        check("the dashboard says which scripts may run", "strict-dynamic" in policy)
        check(
            "every script on the page has this request's nonce",
            bool(scripts) and all(f'nonce="{nonces[0]}"' in s for s in scripts),
            f"{len(scripts)} scripts",
        )
        check("a new nonce each time", nonces[0] not in second.headers["content-security-policy"])
        check("no inline scripts without it", "'unsafe-inline'" not in policy.split("style-src")[0])
        for r in (first, c.get(f"{API}/auth/signup-options")):
            h = r.headers
            kept = (
                h.get("x-frame-options") == "DENY"
                and h.get("x-content-type-options") == "nosniff"
                and "max-age" in h.get("strict-transport-security", "")
            )
            check(f"protective headers on {r.url.path}", kept)
        inside = ["/docs", "/openapi.json", "/health/live", "/metrics", "/.env", "/.git/config"]
        answers = {p: c.get(p).status_code for p in inside}
        check("nothing internal is reachable", set(answers.values()) == {404}, answers)


def strangers() -> None:
    print("--- without an account")
    with browser() as c:
        for path in ("/agents", "/calls", "/platform/services", "/organizations/current"):
            status = c.get(API + path).status_code
            check(f"{path} needs a sign-in", status == 401, status)

        def pieces(size: int) -> Iterator[bytes]:
            for _ in range(size // 65536):
                yield b" " * 65536

        login, as_json = f"{API}/auth/login", {"content-type": "application/json"}
        for what, body in (("3 MB", b" " * 3 * MB), ("3 MB without its length", pieces(3 * MB))):
            r = c.post(login, content=body, headers=as_json)
            # 502 when the API hung up before Caddy had passed on the rest.
            check(f"a request of {what} is refused", r.status_code in (413, 502), r.status_code)
        try:
            status = str(c.post(login, content=b" " * 60 * MB, headers=as_json).status_code)
        except httpx.TransportError as exc:
            status = type(exc).__name__  # hung up on while still sending
        check("a request of 60 MB is refused", status != "200" and "422" not in status, status)

    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    with context.wrap_socket(
        socket.create_connection(("127.0.0.1", 443)), server_hostname="localhost"
    ) as s:
        started = time.monotonic()
        s.settimeout(30)
        s.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\nX-Slow: ")
        try:
            while s.recv(1000):
                pass
            closed = True
        except TimeoutError:
            closed = False
        except OSError:
            closed = True
    check("a visitor who never finishes is cut off", closed, f"{time.monotonic() - started:.0f} s")


def sign_ups() -> tuple[httpx.Client, httpx.Client]:
    print("--- accounts")
    operator, r = sign_up(OPERATOR)
    check("the operator can sign up", r.status_code == 201, r.text[:120] if r.is_error else "")
    r = operator.get(f"{API}/platform/services")
    check("but runs nothing before confirming the address", r.status_code == 403, r.status_code)
    confirm(operator, OPERATOR)
    r = operator.get(f"{API}/platform/services")
    check("after confirming, the AI services page opens", r.status_code == 200, r.status_code)

    email = f"customer-{secrets.token_hex(4)}@example.com"
    customer, _ = sign_up(email)
    r = customer.post(f"{API}/agents", json={"name": "Asha"})
    check("an unconfirmed account can't make anything", r.status_code == 403, r.json()["code"])
    confirm(customer, email)
    r = customer.post(f"{API}/agents", json={"name": "Asha"})
    check("a confirmed one can", r.status_code == 201, r.status_code)

    rules = {"signup": "closed", "signup_allowed": [], "calls_at_once": 5}
    r = customer.put(f"{API}/platform/settings", json=rules)
    check("a customer can't change the platform", r.status_code == 403, r.status_code)
    r = customer.put(f"{API}/platform/connections/openai", json={"api_key": "x" * 20})
    check("or its AI services", r.status_code == 403, r.status_code)
    r = operator.put(f"{API}/platform/settings", json=rules)
    check(
        "the operator changes nothing before two-step sign-in is on",
        r.status_code == 403 and r.json()["code"] == "two_step_required",
        r.status_code,
    )
    two_step_sign_in(operator)
    r = operator.put(f"{API}/platform/settings", json=rules)
    check("the operator closes sign-up", r.status_code == 200, r.status_code)
    time.sleep(2)
    warned = any(
        f"To: {OPERATOR}" in m and "settings were changed" in m
        for m in emails().split("----- email -----")
    )
    check("and is told about the change by email", warned)
    _, r = sign_up(f"stranger-{secrets.token_hex(4)}@example.com")
    check("a stranger can't sign up any more", r.status_code == 403, r.json()["code"])
    return operator, customer


def code(key: str, offset: int = 0) -> str:
    from datetime import UTC, datetime

    from voice_platform.identity.two_step import code_for, step_at

    return code_for(key, step_at(datetime.now(UTC)) + offset)


def two_step_sign_in(operator: httpx.Client) -> None:
    print("--- two-step sign-in")
    r = operator.post(f"{API}/auth/two-step/start", json={"password": PASSWORD})
    key = r.json()["key"]
    r = operator.post(f"{API}/auth/two-step/on", json={"code": code(key)})
    check("the operator turns on two-step sign-in", r.status_code == 200, r.status_code)

    def password_only() -> httpx.Client:
        c = browser()
        r = c.post(f"{API}/auth/login", json={"email": OPERATOR, "password": PASSWORD})
        c.headers["x-csrf-token"] = r.json()["csrf_token"]
        return c

    thief = password_only()
    opened = [thief.get(f"{API}{p}").status_code for p in ("/me", "/platform/services", "/agents")]
    check("the password alone opens nothing", set(opened) == {401}, opened)
    r = thief.put(f"{API}/platform/settings", json={"signup": "open", "signup_allowed": []})
    check("and changes nothing", r.status_code in (401, 422), r.status_code)
    right = code(key, 1)
    wrong = next(c for c in ("000000", "111111") if c != right)
    answers = [
        thief.post(f"{API}/auth/second-step", json={"code": wrong}).json()["code"] for _ in range(5)
    ]
    late = thief.post(f"{API}/auth/second-step", json={"code": right}).json()["code"]
    check(
        "five wrong codes, then even the right one needs the password again",
        answers[-1] == "too_many_tries" and late == "sign_in_again",
        answers[-1],
    )
    no_csrf = browser()
    no_csrf.post(f"{API}/auth/login", json={"email": OPERATOR, "password": PASSWORD})
    r = no_csrf.post(f"{API}/auth/second-step", json={"code": right})
    check("a forged request can't send the code", r.status_code == 403, r.status_code)
    owner = password_only()
    r = owner.post(f"{API}/auth/second-step", json={"code": right})
    check("with the right code the operator is in", r.status_code == 200, r.status_code)
    again = password_only()
    r = again.post(f"{API}/auth/second-step", json={"code": right})
    check("a code works only once", r.status_code == 401, r.status_code)
    r = operator.get(f"{API}/me")
    check("the browser that turned it on stays signed in", r.status_code == 200, r.status_code)


def between_customers(operator: httpx.Client, customer: httpx.Client) -> None:
    print("--- with an account")
    theirs = operator.post(f"{API}/agents", json={"name": "Not yours"}).json()["id"]
    r = customer.get(f"{API}/agents/{theirs}")
    check("another business's agent doesn't exist", r.status_code == 404, r.status_code)
    r = customer.post(f"{API}/agents", json={"name": "x"}, headers={"x-csrf-token": "wrong"})
    check("another site can't act for a signed-in person", r.status_code == 403, r.status_code)
    cookies = [c for c in customer.cookies.jar if "session" in c.name.lower()]
    safe = bool(cookies) and all(c.secure and c.has_nonstandard_attr("HttpOnly") for c in cookies)
    check("scripts can't read the sign-in cookie", safe)

    kb = customer.post(f"{API}/knowledge-bases", json={"name": "Menu"}).json()["id"]
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        with z.open("word/document.xml", "w", force_zip64=True) as f:
            for _ in range(1024):
                f.write(b"\0" * MB)
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    r = customer.post(
        f"{API}/knowledge-bases/{kb}/documents",
        files={"file": ("menu.docx", bomb.getvalue(), kind)},
    )
    status, slowest = str(r.status_code), 0.0
    for _ in range(60 if r.is_success else 0):
        started = time.monotonic()
        status = customer.get(f"{API}/knowledge-documents/{r.json()['id']}").json()["status"]
        slowest = max(slowest, time.monotonic() - started)
        if status == "failed":
            break
        time.sleep(0.5)
    check(
        "a small file that unpacks to 1 GB is refused, and nobody else notices",
        status in ("failed", "422") and slowest < 1,
        f"{len(bomb.getvalue()) / MB:.1f} MB, {status}, slowest other answer {slowest:.2f} s",
    )


def guessing() -> None:
    print("--- guessing")
    with browser() as c:

        def reset(email: str) -> float:
            started = time.monotonic()
            r = c.post(f"{API}/auth/password-reset/request", json={"email": email})
            assert r.status_code in (202, 204), f"{r.status_code} {r.text}"
            return time.monotonic() - started

        reset("nobody-0@example.com")  # opens the connection
        known = [reset(OPERATOR) for _ in range(2)]
        unknown = [reset(f"nobody-{n}@example.com") for n in (1, 2)]
        apart = abs(statistics.mean(known) - statistics.mean(unknown))
        check(
            "a password reset doesn't show who has an account", apart < 0.1, f"{apart:.3f} s apart"
        )

        def guess(n: int) -> int:
            return c.post(
                f"{API}/auth/login",
                json={"email": f"guess-{n}@example.com", "password": "not the password"},
                headers={"x-forwarded-for": f"203.0.113.{n}"},
            ).status_code

        answers = [guess(n) for n in range(60)]
        check(
            "guessing passwords is stopped, also with a faked address",
            answers[0] == 401 and answers[-1] == 429,
            f"after {answers.index(429) if 429 in answers else '-'} guesses",
        )

        def made_up(_: int) -> int:
            cookie = {"cookie": f"vp_session={secrets.token_hex(16)}"}
            return c.get(f"{API}/auth/me", headers=cookie).status_code

        # The budget is per minute: on a slow PC 4000 requests can spread over two minutes and
        # stay under it, so keep going (up to 8000) until one is refused.
        sent: list[int] = []
        with ThreadPoolExecutor(20) as pool:
            while 429 not in sent and len(sent) < 8000:
                sent += pool.map(made_up, range(1000))
        check(
            "a new made-up cookie for every request doesn't help",
            429 in sent,
            f"{sent.count(429)} of {len(sent)} refused",
        )


def inside() -> None:
    print("--- somebody who got into one container")
    for service in ("api", "worker"):
        env = in_container(service, "env").stdout
        told = [
            x
            for x in ("POSTGRES_PASSWORD", "BACKUP_PASSPHRASE", "MIGRATION_DATABASE_URL")
            if re.search(rf"^{x}=.", env, re.M)
        ]
        check(
            f"{service} doesn't know the owner's or backup password", bool(env) and not told, told
        )
        user = in_container(service, "id", "-u").stdout.strip()
        write = in_container(service, "sh", "-c", "touch $HOME/src/x").returncode
        caps = in_container(service, "grep", "CapBnd", "//proc/self/status").stdout.split()[-1]
        check(f"{service} isn't root, has no extra rights", user != "0" and int(caps, 16) == 0)
        check(f"{service} can't change its own program", write != 0)
    connect = (
        "const s=require('net').connect({port:+process.argv[2],host:process.argv[1]});"
        "s.on('connect',()=>{console.log('open');process.exit()}).on('error',()=>process.exit(1));"
        "setTimeout(()=>process.exit(1),3000)"
    )
    ports = (("postgres", "5432"), ("redis", "6379"))
    open_ = [h for h, p in ports if in_container("web", "node", "-e", connect, h, p).stdout]
    reaches = in_container("web", "node", "-e", connect, "api", "8000").stdout.strip()
    check("the dashboard can't reach the database or Redis", reaches == "open" and not open_, open_)


def main() -> None:
    pages()
    strangers()
    operator, customer = sign_ups()
    between_customers(operator, customer)
    inside()
    guessing()  # last: afterwards this address has to wait
    print(f"{sum(results)} of {len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
