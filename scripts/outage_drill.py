"""Live outage drills: a simulated caller is on a real call while one service is switched off.

Local development only: it stops and restarts containers from compose.yaml. Needs the API on
:8000, the local services running, and the agent worker reaching the model through this
script's relay, so the model can be switched off without touching Ollama:

  OLLAMA_BASE_URL=http://127.0.0.1:11555 \
      uv run python -m voice_platform.voice.livekit_worker dev
  uv run python scripts/outage_drill.py            # all drills
  uv run python scripts/outage_drill.py tts stt    # some of them

For each drill it prints what the caller heard (transcribed afterwards), the longest silence
they sat through (about 10 s is the caller's own pause between questions), and how the call was recorded.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import numpy as np
from e2e_voice_call import API, FRAME_MS, SAMPLE_RATE, setup_call, synthesize, to_wav, transcribe
from livekit import rtc

RELAY_PORT = 11555
MODEL = ("127.0.0.1", 11434)


class ModelRelay:
    """Passes requests on to Ollama, or refuses them, or leaves them hanging."""

    def __init__(self) -> None:
        self.mode = "up"

    async def serve(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        if self.mode == "down":
            w.transport.abort()
            return
        r2, w2 = await asyncio.open_connection(*MODEL)

        async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            with contextlib.suppress(OSError):
                while data := await src.read(65536):
                    if self.mode == "down":
                        w.transport.abort()
                        w2.transport.abort()
                        return
                    while self.mode == "hang":  # noqa: ASYNC110
                        await asyncio.sleep(0.1)
                    dst.write(data)
                    await dst.drain()
            dst.close()

        await asyncio.gather(pump(r, w2), pump(r2, w))


def compose(*args: str) -> None:
    subprocess.run(  # noqa: S603
        [  # noqa: S607
            "docker",
            "compose",
            "-f",
            "compose.yaml",
            *args,
        ],
        check=True,
        capture_output=True,
    )


async def wait_for(url: str) -> None:
    async with httpx.AsyncClient(timeout=3) as c:
        for _ in range(120):
            with contextlib.suppress(httpx.HTTPError):
                if (await c.get(url)).status_code < 500:
                    return
            await asyncio.sleep(1)
    raise TimeoutError(url)


async def stop(service: str) -> None:
    await asyncio.to_thread(compose, "stop", "-t", "2", service)


async def start(service: str) -> None:
    await asyncio.to_thread(compose, "start", service)
    if service == "stt":
        await wait_for("http://127.0.0.1:8001/health")
    elif service == "tts":
        await wait_for("http://127.0.0.1:8880/health")
    else:
        await wait_for(f"{API}/health/ready")


@dataclass
class Caller:
    call: dict[str, str]
    room: rtc.Room = field(default_factory=rtc.Room)
    heard: list[np.ndarray] = field(default_factory=list)
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    t0: float = 0.0

    async def join(self) -> None:
        @self.room.on("track_subscribed")
        def _track(track: rtc.Track, *_: Any) -> None:
            if track.kind == rtc.TrackKind.KIND_AUDIO:
                asyncio.ensure_future(self._listen(track))

        @self.room.on("participant_disconnected")
        def _left(_: Any) -> None:
            self.ended.set()

        @self.room.on("disconnected")
        def _gone(_: Any) -> None:
            self.ended.set()

        await self.room.connect(self.call["server_url"], self.call["token"])
        self.t0 = time.perf_counter()
        self._source = rtc.AudioSource(SAMPLE_RATE, 1)
        mic = rtc.LocalAudioTrack.create_audio_track("caller-mic", self._source)
        await self.room.local_participant.publish_track(
            mic, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        )

    async def _listen(self, track: rtc.Track) -> None:
        async for ev in rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1):
            # Place the audio where it was heard, so silences keep their length.
            at = int((time.perf_counter() - self.t0) * SAMPLE_RATE)
            have = sum(len(h) for h in self.heard)
            if at - have > SAMPLE_RATE // 2:
                self.heard.append(np.zeros(at - have, np.int16))
            self.heard.append(np.frombuffer(ev.frame.data, dtype=np.int16).copy())

    async def say(self, samples: np.ndarray) -> None:
        spf = SAMPLE_RATE * FRAME_MS // 1000
        for i in range(0, len(samples), spf):
            chunk = samples[i : i + spf]
            chunk = np.pad(chunk, (0, spf - len(chunk)))
            await self._source.capture_frame(rtc.AudioFrame(chunk.tobytes(), SAMPLE_RATE, 1, spf))

    async def wait(self, seconds: float) -> None:
        """Stay quiet for up to this long (less if the agent ends the call)."""
        until = time.perf_counter() + seconds
        while time.perf_counter() < until and not self.ended.is_set():
            await self.say(np.zeros(SAMPLE_RATE // 5, np.int16))

    async def ask(self, samples: np.ndarray, then_wait: float) -> None:
        if not self.ended.is_set():
            await self.say(samples)
            await self.wait(then_wait)


def longest_silence(audio: np.ndarray) -> float:
    step = SAMPLE_RATE // 10
    loud = [np.abs(audio[i : i + step]).max(initial=0) > 300 for i in range(0, len(audio), step)]
    while loud and not loud[-1]:  # after the last words the call is over, or we hung up
        loud.pop()
    best = run = 0
    for is_loud in loud:
        run = 0 if is_loud else run + 1
        best = max(best, run)
    return best / 10


def record_of(call: dict[str, str]) -> dict[str, Any]:
    with httpx.Client(base_url=API, cookies={"vp_session": call["cookie"]}, timeout=30) as c:
        return dict(c.get(f"/api/v1/calls/{call['call_id']}").json())


async def drill(name: str, relay: ModelRelay, lines: list[np.ndarray]) -> None:
    print(f"\n=== {name}")
    caller = Caller(setup_call())
    q1, q2, q3 = lines
    if name == "database_at_start":
        await stop("postgres")
        await caller.join()
        await caller.wait(30)
        await start("postgres")
    else:
        await caller.join()
        await caller.wait(11)  # the greeting
        if name in ("stt", "tts", "redis"):
            await stop(name)
        elif name == "database":
            await stop("postgres")
        elif name == "model_down":
            relay.mode = "down"
        elif name == "model_hangs":
            relay.mode = "hang"
        wait = 24 if name == "model_hangs" else 14
        await caller.ask(q1, wait)
        await caller.ask(q2, wait)
        if name == "database":  # back before the call ends
            await start("postgres")
        await caller.ask(q3, wait)
        relay.mode = "up"
        if name in ("stt", "tts", "redis"):
            await start(name)
    agent_ended = caller.ended.is_set()
    await caller.room.disconnect()
    await asyncio.sleep(6)
    audio = np.concatenate(caller.heard) if caller.heard else np.zeros(1, np.int16)
    heard = await asyncio.to_thread(transcribe, to_wav(audio, SAMPLE_RATE))
    print(f"caller heard: {heard}")
    print(f"longest silence: {longest_silence(audio):.1f}s, agent ended the call: {agent_ended}")
    d = record_of(caller.call)
    print(f"recorded as: {d['status']} / {d['end_reason']} / {d['outcome']}, turns {d['turns']}")
    for t in d["transcript"] or []:
        print(f"  {t['role']}: {t['text']}")
    kinds = [e["type"] for e in d["timeline"]]
    print("  events:", ", ".join(k for k in dict.fromkeys(kinds) if k not in ("user_turn",)))


DRILLS = (
    "baseline",
    "model_down",
    "model_hangs",
    "stt",
    "tts",
    "database",
    "database_at_start",
    "redis",
)


async def main() -> None:
    chosen = sys.argv[1:] or list(DRILLS)
    relay = ModelRelay()
    server = await asyncio.start_server(relay.serve, "127.0.0.1", RELAY_PORT)
    lines = [
        synthesize("Hi, what time do you close today?"),
        synthesize("Hello? What time do you close today?"),
        synthesize("And are you open on Sunday?"),
    ]
    async with server:
        for name in chosen:
            await drill(name, relay, lines)


if __name__ == "__main__":
    asyncio.run(main())
