"""Load tests: many simulated callers at once, and many dashboard requests at once.

Local development only. Needs the API on :8000 with limits out of the way, the local
services, Ollama and an agent worker:

  CALLS_AT_ONCE_PER_BUSINESS=200 MONTHLY_MINUTES_PER_BUSINESS=0 API_RATE_LIMIT_PER_MINUTE=1000000
  uv run python scripts/load_test.py calls 1 2 4 8    # rounds with this many callers
  uv run python scripts/load_test.py api 1 10 50      # this many people using the dashboard

Run the worker on Linux when measuring calls (docs/deployment.md, "How many calls"): on
Windows every call shares one process. Each caller hears the greeting, asks three questions
and hangs up. Times are what the caller hears: from the end of their question to the agent's
first sound.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import httpx
import numpy as np
import psutil  # type: ignore[import-untyped]
from e2e_voice_call import API, FRAME_MS, SAMPLE_RATE, synthesize
from livekit import rtc

QUESTIONS = (
    "Hi, what time do you close today?",
    "And are you open on Sunday?",
    "Great. Can you tell me the opening time on Monday?",
)
SPF = SAMPLE_RATE * FRAME_MS // 1000
LOUD = 300
QUIET_SECONDS = 1.5  # the agent has finished speaking
GIVE_UP = 45.0
RING_WITHIN = float(os.environ.get("RING_WITHIN", "5"))  # seconds in which a round's callers ring
CALLERS_PER_PROCESS = 4


def percentile(values: list[float], p: float) -> float:
    return sorted(values)[min(len(values) - 1, int(len(values) * p))]


def spread(values: list[float]) -> str:
    if not values:
        return "none"
    return (
        f"median {statistics.median(values):.2f}s, 95% within {percentile(values, 0.95):.2f}s, "
        f"slowest {max(values):.2f}s"
    )


async def sign_in() -> httpx.AsyncClient:
    c = httpx.AsyncClient(base_url=API, timeout=60, limits=httpx.Limits(max_connections=500))
    creds = {"email": "demo-owner@example.com", "password": "demo-password-123"}
    r = await c.post("/api/v1/auth/login", json=creds)
    r.raise_for_status()
    c.headers["x-csrf-token"] = r.json()["csrf_token"]
    return c


async def make_agent(c: httpx.AsyncClient) -> str:
    agent = (await c.post("/api/v1/agents", json={"name": "Load test"})).json()["id"]
    draft = (await c.get(f"/api/v1/agents/{agent}/configuration")).json()
    cfg = draft["config"]
    days = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    cfg["business"]["hours"] = {d: [{"open": "08:00", "close": "20:00"}] for d in days}
    cfg["greeting"] = "Hi, thanks for calling Sunrise Cafe. How can I help?"
    body = {"revision": draft["revision"], "config": cfg}
    (await c.put(f"/api/v1/agents/{agent}/configuration", json=body)).raise_for_status()
    (await c.post(f"/api/v1/agents/{agent}/versions", json={})).raise_for_status()
    return str(agent)


@dataclass
class Caller:
    call_id: str = ""
    greeting: float | None = None  # seconds from joining to the first word
    replies: list[float] = field(default_factory=list)
    problem: str | None = None
    _last_loud: float = 0.0
    _listening: list[Any] = field(default_factory=list)  # kept, or they are garbage collected
    _gone: asyncio.Event = field(default_factory=asyncio.Event)

    async def _listen(self, track: rtc.Track) -> None:
        async for ev in rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1):
            if np.abs(np.frombuffer(ev.frame.data, dtype=np.int16)).max(initial=0) > LOUD:
                self._last_loud = time.perf_counter()

    async def _hears_something(self, since: float) -> float | None:
        """Seconds until the agent speaks, or None."""
        while time.perf_counter() - since < GIVE_UP and not self._gone.is_set():
            if self._last_loud > since:
                return self._last_loud - since
            await asyncio.sleep(0.02)
        return None

    async def _until_quiet(self) -> None:
        while time.perf_counter() - self._last_loud < QUIET_SECONDS:  # noqa: ASYNC110
            await asyncio.sleep(0.05)

    async def run(self, c: httpx.AsyncClient, agent: str, clips: list[np.ndarray]) -> None:
        room = rtc.Room()

        @room.on("track_subscribed")
        def _track(track: rtc.Track, *_: Any) -> None:
            if track.kind == rtc.TrackKind.KIND_AUDIO:
                self._listening.append(asyncio.ensure_future(self._listen(track)))

        @room.on("participant_disconnected")
        def _left(_: Any) -> None:
            self._gone.set()

        try:
            r = await c.post(f"/api/v1/agents/{agent}/test-calls", json={})
            if r.status_code != 201:
                self.problem = f"refused: {r.json().get('code')}"
                return
            call = r.json()
            self.call_id = call["call_id"]
            joined = time.perf_counter()
            await room.connect(call["server_url"], call["token"])
            source = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=200)
            mic = rtc.LocalAudioTrack.create_audio_track("caller-mic", source)
            await room.local_participant.publish_track(
                mic, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
            )
            speech: asyncio.Queue[np.ndarray] = asyncio.Queue()
            said = asyncio.Event()

            async def microphone() -> None:
                silence = np.zeros(SPF, np.int16)
                while True:  # an open line: silence between sentences
                    if speech.empty():
                        await source.capture_frame(
                            rtc.AudioFrame(silence.tobytes(), SAMPLE_RATE, 1, SPF)
                        )
                        continue
                    samples = speech.get_nowait()
                    samples = np.pad(samples, (0, -len(samples) % SPF))
                    for i in range(0, len(samples), SPF):
                        await source.capture_frame(
                            rtc.AudioFrame(samples[i : i + SPF].tobytes(), SAMPLE_RATE, 1, SPF)
                        )
                    said.set()

            talking = asyncio.create_task(microphone())
            self.greeting = await self._hears_something(joined)
            if self.greeting is None:
                self.problem = "nobody answered"
            else:
                for clip in clips:
                    await self._until_quiet()
                    said.clear()
                    speech.put_nowait(clip)
                    await said.wait()
                    reply = await self._hears_something(time.perf_counter() + 0.2)  # line delay
                    if reply is None:
                        self.problem = "no reply"
                        break
                    self.replies.append(reply + 0.2)
                else:
                    await self._until_quiet()
            talking.cancel()
        except Exception as exc:
            self.problem = repr(exc)[:200]
        finally:
            with contextlib.suppress(Exception):
                await room.disconnect()


def trimmed(clip: np.ndarray) -> np.ndarray:
    """Without the silence around the words, so "the end of the question" is exact."""
    loud = np.flatnonzero(np.abs(clip) > LOUD)
    return clip[loud[0] : loud[-1] + 1]


Result = tuple[str, float | None, list[float], str | None]


def some_callers(
    cookies: dict[str, str], csrf: str, agent: str, waits: list[float], clips: list[np.ndarray]
) -> list[Result]:
    """Runs in its own process: many callers in one would slow each other down."""

    async def go() -> list[Result]:
        callers = [Caller() for _ in waits]
        async with httpx.AsyncClient(
            base_url=API, timeout=60, cookies=cookies, headers={"x-csrf-token": csrf}
        ) as c:

            async def later(wait: float, caller: Caller) -> None:
                await asyncio.sleep(wait)
                await caller.run(c, agent, clips)

            await asyncio.gather(*(later(w, x) for w, x in zip(waits, callers, strict=True)))
        return [(x.call_id, x.greeting, x.replies, x.problem) for x in callers]

    return asyncio.run(go())


async def calls_round(
    pool: ProcessPoolExecutor, c: httpx.AsyncClient, agent: str, n: int, clips: list[np.ndarray]
) -> None:

    cpu: list[float] = []

    async def watch() -> None:
        psutil.cpu_percent()
        while True:
            await asyncio.sleep(2)
            cpu.append(psutil.cpu_percent())

    watcher = asyncio.create_task(watch())
    waits = [i * min(0.5, RING_WITHIN / n) for i in range(n)]
    groups = max(1, -(-n // CALLERS_PER_PROCESS))
    loop = asyncio.get_running_loop()
    done = await asyncio.gather(
        *(
            loop.run_in_executor(
                pool,
                some_callers,
                dict(c.cookies),
                c.headers["x-csrf-token"],
                agent,
                waits[g::groups],
                clips,
            )
            for g in range(groups)
        )
    )
    callers = [Caller(i, g, r, p) for group in done for i, g, r, p in group]
    watcher.cancel()
    await asyncio.sleep(6)

    parts: dict[str, list[float]] = {}
    ends: Counter[str] = Counter()
    for caller in callers:
        if not caller.call_id:
            continue
        d = (await c.get(f"/api/v1/calls/{caller.call_id}")).json()
        ends[f"{d['status']}/{d['end_reason']}"] += 1
        for ev in d["timeline"]:
            for k, v in ev["data"].items() if ev["type"] == "turn_timing" else ():
                if k.endswith("_ms"):
                    parts.setdefault(k, []).append(v / 1000)
    print(f"\n== {n} callers at once (this PC's processor: {statistics.mean(cpu or [0]):.0f}%)")
    print(f"greeting heard:  {spread([x.greeting for x in callers if x.greeting is not None])}")
    print(f"replies heard:   {spread([r for x in callers for r in x.replies])}")
    for name, values in sorted(parts.items()):
        print(f"  {name:20} {spread(values)}")
    print(f"call records:    {dict(ends)}")
    problems = Counter(x.problem for x in callers if x.problem)
    print(f"finished:        {n - sum(problems.values())} of {n} {dict(problems) or ''}")


async def calls(counts: list[int]) -> None:
    clips = [trimmed(await asyncio.to_thread(synthesize, q)) for q in QUESTIONS]
    c = await sign_in()
    agent = await make_agent(c)
    with ProcessPoolExecutor(max_workers=16) as pool:
        for n in counts:
            # Start the callers' processes first, so that isn't part of the measurement.
            list(pool.map(time.sleep, [0.5] * 16))
            await calls_round(pool, c, agent, n, clips)
    await c.aclose()


PAGES = (  # what the dashboard asks for on Home, Calls and Analytics
    "/api/v1/me",
    "/api/v1/agents",
    "/api/v1/calls?limit=100",
    "/api/v1/analytics/calls?days=1",
    "/api/v1/usage/current",
    "/api/v1/phone-numbers",
    "/api/v1/knowledge-bases",
    "/api/v1/analytics/calls?days=90",
)


async def api(counts: list[int], seconds: float = 15) -> None:
    c = await sign_in()
    for n in counts:
        took: dict[str, list[float]] = {p: [] for p in PAGES}
        bad: Counter[str] = Counter()
        stop = time.perf_counter() + seconds

        async def person(
            offset: int,
            took: dict[str, list[float]] = took,
            bad: Counter[str] = bad,
            stop: float = stop,
        ) -> None:
            i = offset
            while time.perf_counter() < stop:
                path = PAGES[i % len(PAGES)]
                i += 1
                t0 = time.perf_counter()
                try:
                    r = await c.get(path)
                    if r.status_code != 200:
                        bad[f"{r.status_code} {path}"] += 1
                except httpx.HTTPError as exc:
                    bad[type(exc).__name__] += 1
                took[path].append(time.perf_counter() - t0)

        await asyncio.gather(*(person(i) for i in range(n)))
        every = [t for v in took.values() for t in v]
        print(f"\n== {n} requests at a time: {len(every) / seconds:.0f} per second")
        print(f"all: {spread(every)}; errors: {dict(bad) or 'none'}")
        for path, v in took.items():
            print(f"  {path:34} {spread(v)}")
    await c.aclose()


if __name__ == "__main__":
    what, *numbers = sys.argv[1:] or ["calls"]
    counts = [int(n) for n in numbers] or [1, 2, 4]
    asyncio.run(api(counts) if what == "api" else calls(counts))
