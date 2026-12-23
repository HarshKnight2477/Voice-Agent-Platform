"""HTTP hardening middleware: security headers, an API-wide rate limit and a size limit.

All are pure ASGI middleware (no BaseHTTPMiddleware), so streaming responses are unaffected.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from voice_platform.shared.logging import get_logger

log = get_logger(__name__)

_API_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
]
# JSON APIs never need to load or run anything.
_API_CSP = (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'")
_NO_STORE = (b"cache-control", b"no-store")
_HSTS = (b"strict-transport-security", b"max-age=63072000; includeSubDomains")
# The interactive API docs page (non-production only) loads its own scripts.
_DOCS_PATHS = ("/docs", "/openapi.json")


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, *, hsts: bool) -> None:
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope["path"]

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(_API_HEADERS)
                if not path.startswith(_DOCS_PATHS):
                    headers.append(_API_CSP)
                if path.startswith("/api/"):
                    headers.append(_NO_STORE)
                if self.hsts:
                    headers.append(_HSTS)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


def client_network(address: str | None) -> str:
    """Who to count requests for. One IPv6 connection gets at least a /64, so counting single
    IPv6 addresses would let anybody start again with a new one."""
    try:
        ip = ipaddress.ip_address(address or "")
    except ValueError:
        return address or "unknown"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is None:
            return str(ipaddress.ip_network((ip, 64), strict=False))
        ip = ip.ipv4_mapped
    return str(ip)


class WebsiteOnlyMiddleware:
    """For an API that the internet reaches through a tunnel, with the website hosted elsewhere:
    answers only the website, which proves itself with a shared secret. The website also says
    who the visitor is, so that limits per address count visitors and not the website."""

    SECRET_HEADER = b"x-web-proxy-secret"
    ADDRESS_HEADER = b"x-web-client-ip"

    def __init__(self, app: ASGIApp, *, secret: str) -> None:
        self.app = app
        self.secret = secret.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        if scope["type"] != "http" or not hmac.compare_digest(
            headers.get(self.SECRET_HEADER, b""), self.secret
        ):
            if scope["type"] == "http":
                await _refuse(
                    scope, send, 404, "not_found", "Not found.", (b"connection", b"close")
                )
            else:
                await send({"type": "websocket.close", "code": 1008})
            return
        client: tuple[str, int] | None
        try:
            address = headers.get(self.ADDRESS_HEADER, b"").decode("latin-1").strip()
            client = (str(ipaddress.ip_address(address)), 0)
        except ValueError:
            client = None  # not known; never a word, because the database stores addresses
        hidden = (self.SECRET_HEADER, self.ADDRESS_HEADER)
        await self.app(
            {
                **scope,
                "client": client,
                "headers": [h for h in scope["headers"] if h[0] not in hidden],
            },
            receive,
            send,
        )


class RateLimitMiddleware:
    """Request budget for /api/*: per address, and per session (hashed cookie). Always per
    address too, because anybody can send a new made-up cookie with every request. An address
    gets more than a session, since a whole office can share one. Uses app.state.rate_limiter;
    fails open if unavailable."""

    PER_ADDRESS = 5  # times the budget of one session

    def __init__(self, app: ASGIApp, *, per_minute: int, cookie_name: str) -> None:
        self.app = app
        self.per_minute = per_minute
        self.cookie_name = cookie_name.encode()

    def _budgets(self, scope: Scope) -> list[tuple[str, int]]:
        client = scope.get("client")
        address = f"ip:{client_network(client[0] if client else None)}"
        for name, value in scope.get("headers", []):
            if name == b"cookie":
                for part in value.split(b";"):
                    k, _, v = part.strip().partition(b"=")
                    if k == self.cookie_name and v:
                        session = f"s:{hashlib.sha256(v).hexdigest()[:32]}"
                        return [
                            (address, self.per_minute * self.PER_ADDRESS),
                            (session, self.per_minute),
                        ]
        return [(address, self.per_minute * self.PER_ADDRESS), (f"{address}:out", self.per_minute)]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        app = scope.get("app")
        limiter = getattr(app.state, "rate_limiter", None) if app is not None else None
        if limiter is not None:
            try:
                allowed = True
                for key, limit in self._budgets(scope):
                    if not await limiter.hit(f"api:{key}", limit=limit, window_seconds=60):
                        allowed = False
                        break
            except Exception as exc:
                log.error("rate_limit.unavailable", error=type(exc).__name__)
                allowed = True
            if not allowed:
                await _refuse(
                    scope,
                    send,
                    429,
                    "rate_limited",
                    "Too many requests. Please slow down.",
                    (b"retry-after", b"60"),
                )
                return
        await self.app(scope, receive, send)


class _TooLargeError(Exception):
    pass


class BodyLimitMiddleware:
    """Refuses request bodies that are too large, while they arrive. The framework reads a body
    completely, even before it checks who is asking: without a limit, one anonymous request
    could fill the memory or the disk."""

    def __init__(self, app: ASGIApp, *, max_bytes: int, max_upload_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.max_upload_bytes = max_upload_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        upload = headers.get(b"content-type", b"").startswith(b"multipart/form-data")
        limit = self.max_upload_bytes if upload else self.max_bytes
        received = 0
        refused = answered = False

        async def limited_receive() -> Message:
            nonlocal received, refused
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    refused = True
                    raise _TooLargeError
            return message

        async def limited_send(message: Message) -> None:
            nonlocal answered
            if refused and not answered:
                return  # the app's own idea of what went wrong
            answered = True
            await send(message)

        declared = headers.get(b"content-length", b"0")
        if declared.isdigit() and int(declared) > limit:
            refused = True
        else:
            try:
                await self.app(scope, limited_receive, limited_send)
            except _TooLargeError:
                pass
        if refused and not answered:
            await _refuse(
                scope,
                send,
                413,
                "too_large",
                "That is too large.",
                (b"connection", b"close"),
            )


async def _refuse(
    scope: Scope, send: Send, status: int, code: str, title: str, header: tuple[bytes, bytes]
) -> None:
    body = json.dumps(
        {
            "type": f"https://errors.voice-platform.dev/{code}",
            "title": title,
            "status": status,
            "code": code,
            "request_id": scope.get("state", {}).get("request_id"),
        }
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/problem+json"),
                header,
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
