"""The database going away and coming back, during calls and API requests.

A small relay stands between the code and PostgreSQL, so one test can cut the connection
(server gone) or freeze it (server stuck) without touching the real server.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from api_harness import Harness, csrf, make_harness, signup
from sqlalchemy import text
from sqlalchemy.engine.url import URL
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from voice_platform.calls.cleanup import GRACE, LONGEST, NEVER_JOINED, close_lost_calls
from voice_platform.calls.recorder import CallRecorder
from voice_platform.infrastructure.database import create_engine, create_sessionmaker
from voice_platform.runtime.llm import Usage
from voice_platform.runtime.session import TurnMetrics, TurnResult
from voice_platform.shared.config import get_settings

pytestmark = pytest.mark.integration


class Relay:
    def __init__(self, host: str, port: int) -> None:
        self._target = (host, port)
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._flowing = asyncio.Event()
        self._flowing.set()
        self.port = 0

    async def up(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def cut(self) -> None:
        assert self._server is not None
        self._server.close()
        for w in list(self._writers):
            w.transport.abort()
        await asyncio.sleep(0.05)

    def freeze(self) -> None:
        self._flowing.clear()

    def thaw(self) -> None:
        self._flowing.set()

    async def _serve(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        r2, w2 = await asyncio.open_connection(*self._target)
        self._writers |= {w, w2}

        async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            with contextlib.suppress(OSError):
                while data := await src.read(65536):
                    await self._flowing.wait()
                    dst.write(data)
                    await dst.drain()
            dst.close()

        await asyncio.gather(pump(r, w2), pump(r2, w))
        self._writers -= {w, w2}


@pytest.fixture
async def relay(test_database: tuple[URL, URL]) -> AsyncIterator[Relay]:
    url = test_database[1]
    proxy = Relay(url.host or "127.0.0.1", url.port or 5432)
    await proxy.up()
    yield proxy
    proxy.thaw()
    with contextlib.suppress(Exception):
        await proxy.cut()


@pytest.fixture
async def relayed(
    relay: Relay, test_database: tuple[URL, URL]
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """The platform's own engine settings, through the relay, with short timeouts."""
    url = test_database[1].set(host="127.0.0.1", port=relay.port, drivername="postgresql")
    settings = get_settings().model_copy(
        update={
            "database_url": url.render_as_string(hide_password=False),
            "database_connect_timeout_seconds": 0.5,
            "database_command_timeout_seconds": 0.5,
        }
    )
    engine = create_engine(settings)
    yield create_sessionmaker(engine)
    relay.thaw()
    await engine.dispose()


async def _test_call(h: Harness) -> tuple[uuid.UUID, uuid.UUID]:
    """(organization, call) for a new browser test call."""
    headers = csrf(await signup(h, org="Outage Cafe"))
    agent = (await h.client.post("/api/v1/agents", json={"name": "Desk"}, headers=headers)).json()
    await h.client.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=headers)
    call = (
        await h.client.post(f"/api/v1/agents/{agent['id']}/test-calls", json={}, headers=headers)
    ).json()
    org = (await h.client.get("/api/v1/organizations/current")).json()["id"]
    return uuid.UUID(org), uuid.UUID(call["call_id"])


def _turn(say: str) -> TurnResult:
    return TurnResult(
        say=say,
        metrics=TurnMetrics(total_ms=100, usage=Usage(10, 1)),
        events=[{"type": "llm_response"}],
    )


async def _detail(h: Harness, call_id: uuid.UUID) -> Any:
    r = await h.client.get(f"/api/v1/calls/{call_id}")
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- during a call


@pytest.mark.parametrize("how", ["cut", "frozen"])
async def test_nothing_is_lost_and_nobody_waits_when_the_database_drops_mid_call(
    harness: Harness, relay: Relay, relayed: async_sessionmaker[AsyncSession], how: str
) -> None:
    org, call_id = await _test_call(harness)
    rec = CallRecorder(relayed, org, call_id)
    rec.mark_started()
    rec.record_turn("First question", _turn("First answer"), turns=1, intent=None)
    assert await rec.flush()

    if how == "cut":
        await relay.cut()
    else:
        relay.freeze()
    t0 = time.perf_counter()
    rec.record_turn("Second question", _turn("Second answer"), turns=2, intent="hours")
    rec.event("turn_timing", response_ms=900)
    assert time.perf_counter() - t0 < 0.05  # the reply is not held up
    assert not await rec.flush(1.5)

    if how == "cut":
        await relay.up()
    else:
        relay.thaw()
    rec.record_turn("Third question", _turn("Third answer"), turns=3, intent="hours")
    rec.end(status="completed", end_reason="caller_hung_up", outcome="answered")
    assert await rec.close(20)

    call = await _detail(harness, call_id)
    assert [m["text"] for m in call["transcript"]] == [
        f"{n} {what}" for n in ("First", "Second", "Third") for what in ("question", "answer")
    ]
    assert call["status"] == "completed" and call["turns"] == 3
    assert call["input_tokens"] == 30  # a repeated write never counts twice
    assert [e["type"] for e in call["timeline"]].count("llm_response") == 3


async def test_a_repeated_write_whose_first_try_was_saved_changes_nothing(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    """The database saved it but the confirmation was lost, so it is sent again."""
    org, call_id = await _test_call(harness)
    rec = CallRecorder(app_sessions, org, call_id)
    commits = 0
    original = rec._tx

    @contextlib.asynccontextmanager
    async def tx() -> AsyncIterator[AsyncSession]:
        nonlocal commits
        async with original() as s:
            yield s
        commits += 1
        if commits == 1:
            raise ConnectionResetError

    rec._tx = tx  # type: ignore[method-assign]
    rec.record_turn("Hi", _turn("Hello"), turns=1, intent=None)
    assert await rec.close()
    call = await _detail(harness, call_id)
    assert len(call["transcript"]) == 2 and call["input_tokens"] == 10


async def test_a_refused_write_is_dropped_and_the_rest_still_saved(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    org, call_id = await _test_call(harness)
    rec = CallRecorder(app_sessions, org, call_id)
    rec.end(status="not-a-status", end_reason="x")
    rec.record_turn("Hi", _turn("Hello"), turns=1, intent=None)
    assert await rec.close()
    assert len((await _detail(harness, call_id))["transcript"]) == 2


async def test_closing_gives_up_after_the_limit(
    harness: Harness, relay: Relay, relayed: async_sessionmaker[AsyncSession]
) -> None:
    org, call_id = await _test_call(harness)
    await relay.cut()
    rec = CallRecorder(relayed, org, call_id)
    rec.end(status="completed", end_reason="caller_hung_up")
    t0 = time.perf_counter()
    assert not await rec.close(1.0)
    assert time.perf_counter() - t0 < 3


# ---------------------------------------------------------------- calls nobody is running


class Rooms:
    def __init__(self, *rooms: str, down: bool = False) -> None:
        self.rooms, self.down = set(rooms), down

    async def active_rooms(self) -> set[str]:
        if self.down:
            raise ConnectionRefusedError
        return self.rooms


async def _open(engine: AsyncEngine, call_id: uuid.UUID) -> bool:
    async with engine.connect() as c:
        found = await c.scalar(
            text("SELECT count(*) FROM open_calls WHERE call_id = :c"), {"c": call_id}
        )
    return bool(found)


async def test_a_call_whose_worker_died_is_closed_but_a_live_one_is_not(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    org, call_id = await _test_call(harness)
    room = f"call-{call_id.hex}"
    rec = CallRecorder(app_sessions, org, call_id)
    rec.mark_started()
    rec.record_turn("Hi", _turn("Hello"), turns=1, intent=None)
    assert await rec.close()
    later = datetime.now(UTC) + GRACE + timedelta(seconds=5)

    async def status_after(rooms: Rooms, now: datetime) -> str:
        await close_lost_calls(app_sessions, rooms, now=now)  # type: ignore[arg-type]
        return str((await _detail(harness, call_id))["status"])

    assert await status_after(Rooms(), datetime.now(UTC)) == "in_progress"  # too soon
    assert await status_after(Rooms(room), later) == "in_progress"  # still being run
    assert await status_after(Rooms(down=True), later) == "in_progress"  # can't tell: leave it
    assert await status_after(Rooms(), later) == "failed"
    call = await _detail(harness, call_id)
    assert call["end_reason"] == "connection_lost"
    ended = datetime.fromisoformat(call["ended_at"])
    assert abs(ended - datetime.now(UTC)) < timedelta(minutes=1)  # the last words, not `later`
    assert not await _open(owner_engine, call_id)


async def test_unjoined_and_very_old_calls_are_closed(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    _, call_id = await _test_call(harness)
    now = datetime.now(UTC)
    sm: Any = app_sessions
    nothing: Any = Rooms()
    await close_lost_calls(sm, nothing, now=now + timedelta(minutes=10))
    assert (await _detail(harness, call_id))["status"] == "created"  # the link still works
    unknown: Any = Rooms(down=True)
    await close_lost_calls(sm, unknown, now=now + NEVER_JOINED + timedelta(minutes=1))
    assert (await _detail(harness, call_id))["status"] == "created"
    await close_lost_calls(sm, unknown, now=now + LONGEST + timedelta(minutes=1))
    call = await _detail(harness, call_id)
    assert (call["status"], call["end_reason"]) == ("failed", "never_connected")


async def test_a_finished_call_is_only_taken_off_the_list(
    harness: Harness, app_sessions: async_sessionmaker[AsyncSession], owner_engine: AsyncEngine
) -> None:
    org, call_id = await _test_call(harness)
    rec = CallRecorder(app_sessions, org, call_id)
    rec.mark_started()
    rec.end(status="completed", end_reason="caller_hung_up", outcome="answered")
    assert await rec.close()
    assert not await _open(owner_engine, call_id)  # its line is free at once
    async with owner_engine.begin() as c:  # left behind some other way
        await c.execute(
            text("INSERT INTO open_calls (call_id, organization_id) VALUES (:c, :o)"),
            {"c": call_id, "o": org},
        )
    rooms: Any = Rooms()
    await close_lost_calls(app_sessions, rooms, now=datetime.now(UTC) + timedelta(hours=9))
    assert (await _detail(harness, call_id))["status"] == "completed"
    assert not await _open(owner_engine, call_id)


# ---------------------------------------------------------------- the API


@pytest.mark.parametrize("how", ["cut", "frozen"])
async def test_the_api_says_try_again_and_recovers(
    relay: Relay, relayed: async_sessionmaker[AsyncSession], how: str
) -> None:
    async for h in make_harness(relayed):
        h.client._transport.raise_app_exceptions = False  # type: ignore[attr-defined]
        await signup(h, org="Outage Cafe")
        if how == "cut":
            await relay.cut()
        else:
            relay.freeze()
        t0 = time.perf_counter()
        r = await h.client.get("/api/v1/agents")
        assert r.status_code == 503, r.text
        assert r.json()["code"] == "temporarily_unavailable" and r.headers["retry-after"]
        assert "sql" not in json.dumps(r.json()).lower()
        assert time.perf_counter() - t0 < 5
        if how == "cut":
            await relay.up()
        else:
            relay.thaw()
        assert (await h.client.get("/api/v1/agents")).status_code == 200
