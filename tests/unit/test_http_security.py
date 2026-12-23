"""Limits every request meets before the app does: how large, and how many from whom."""

from __future__ import annotations

import io
import zipfile
from collections.abc import AsyncIterator, Iterator

import pytest
from fastapi import FastAPI, Request, UploadFile
from httpx import ASGITransport, AsyncClient

from voice_platform.knowledge.parsing import ParseError
from voice_platform.knowledge.reader import _bare_environment, read_document
from voice_platform.shared.http_security import (
    BodyLimitMiddleware,
    RateLimitMiddleware,
    WebsiteOnlyMiddleware,
    client_network,
)


class Counter:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> bool:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key] <= limit


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(BodyLimitMiddleware, max_bytes=1000, max_upload_bytes=5000)
    app.add_middleware(RateLimitMiddleware, per_minute=10, cookie_name="vp_session")
    app.state.rate_limiter = Counter()

    @app.post("/api/read")
    async def read(request: Request) -> int:
        return len(await request.body())

    @app.post("/api/upload")
    async def upload(file: UploadFile) -> int:
        return len(await file.read())

    return app


def _client(app: FastAPI, address: str = "203.0.113.7") -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, client=(address, 1)), base_url="http://test"
    )


async def test_a_body_that_is_too_large_is_refused() -> None:
    read = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal read
        while True:
            read += 100
            yield b"x" * 100

    async with _client(_app()) as c:
        assert (await c.post("/api/read", content=b"x" * 1000)).json() == 1000
        declared = await c.post("/api/read", content=b"x" * 1001)
        assert declared.status_code == 413 and declared.json()["code"] == "too_large"
        # Without saying how long it is: stopped on the way, not after reading it all.
        assert (await c.post("/api/read", content=endless())).status_code == 413
        assert read <= 1200


async def test_uploads_have_their_own_limit() -> None:
    async with _client(_app()) as c:
        assert (await c.post("/api/upload", files={"file": b"x" * 3000})).json() == 3000
        assert (await c.post("/api/upload", files={"file": b"x" * 6000})).status_code == 413


async def test_new_cookies_do_not_get_around_the_request_limit() -> None:
    app = _app()
    async with _client(app) as c:

        async def answers(cookies: Iterator[str]) -> list[int]:
            return [
                (await c.post("/api/read", headers={"cookie": f"vp_session={x}"})).status_code
                for x in cookies
            ]

        same = await answers(iter(["one"] * 11))
        assert same == [200] * 10 + [429]
        made_up = await answers(str(n) for n in range(50))
        assert made_up.count(429) == 11  # 50 for the address, 11 of them used up above
    async with _client(app, "203.0.113.8") as c:  # somebody else isn't affected
        assert (await c.post("/api/read")).status_code == 200


@pytest.mark.parametrize(
    ("address", "counted_as"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"),
        ("testclient", "testclient"),
        (None, "unknown"),
    ],
)
def test_who_requests_are_counted_for(address: str | None, counted_as: str) -> None:
    assert client_network(address) == counted_as


# ---------------------------------------------------------------- files from strangers


async def test_files_are_read_in_a_process_of_their_own() -> None:
    sections = await read_document("text/markdown", "# Hours\nOpen from 8 to 8. ☕".encode())
    assert [(s.heading, s.text) for s in sections] == [("Hours", "Open from 8 to 8. ☕")]
    with pytest.raises(ParseError, match="too complicated"):
        await read_document("text/markdown", b"# Hours\nOpen", time_limit=0.01)


async def test_a_small_file_that_unpacks_to_a_huge_one_is_refused() -> None:
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", bytes(101 * 1024**2))
    assert len(bomb.getvalue()) < 200_000
    with pytest.raises(ParseError):
        await read_document("application/wordprocessingml.document", bomb.getvalue())


def test_the_file_reader_gets_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_SECRET_KEY", "secret")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    assert not {"APP_SECRET_KEY", "DATABASE_URL"} & set(_bare_environment())


async def test_only_the_website_is_answered_and_visitors_are_counted_apart() -> None:
    app = FastAPI()
    app.add_middleware(WebsiteOnlyMiddleware, secret="s" * 40)

    @app.get("/api/who")
    async def who(request: Request) -> dict[str, object]:
        ip = request.client.host if request.client else None
        return {"ip": ip, "secret": "x-web-proxy-secret" in request.headers}

    async with _client(app) as c:
        assert (await c.get("/api/who")).status_code == 404
        assert (await c.get("/docs", headers={"x-web-proxy-secret": "wrong"})).status_code == 404
        ok = {"x-web-proxy-secret": "s" * 40}
        there = await c.get("/api/who", headers=ok | {"x-web-client-ip": "198.51.100.4"})
        assert there.json() == {"ip": "198.51.100.4", "secret": False}
        made_up = await c.get("/api/who", headers=ok | {"x-web-client-ip": "nonsense"})
        assert made_up.json()["ip"] is None
