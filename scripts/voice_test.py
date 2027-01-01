"""Voice tests: how the agent copes with the way people really talk on the phone.

Local development only. Needs the API on :8000, the local speech services, Ollama and an
agent worker (use the Linux one, scripts/linux_worker.sh, for times that mean something):

  uv run python scripts/voice_test.py                    # every scenario, once
  uv run python scripts/voice_test.py barge_in noise_10 --times 3

Each scenario is a real call by a simulated caller (a synthesised voice, with made-up noise).
It is checked on what came down the line and on the call record. Recordings of failed calls
are kept in .e2e/voice/ (caller left, agent right).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import statistics
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import numpy as np
from e2e_voice_call import OUT, SAMPLE_RATE, synthesize, transcribe
from e2e_voice_call import to_wav as mono_wav
from livekit import rtc
from load_test import sign_in, trimmed

SPF = SAMPLE_RATE // 50  # 20 ms
LOUD = 300
Clip = np.ndarray
_clips: dict[tuple[str, str], Clip] = {}


# ---------------------------------------------------------------- sound


def voice(text: str, who: str = "am_michael") -> Clip:
    if (text, who) not in _clips:
        _clips[text, who] = trimmed(synthesize(text, who))
    return _clips[text, who]


def pause(seconds: float) -> Clip:
    return np.zeros(int(SAMPLE_RATE * seconds), np.int16)


def level(clip: np.ndarray) -> float:
    return float(np.sqrt(np.mean(clip.astype(np.float64) ** 2)))


def at_level(clip: np.ndarray, rms: float) -> Clip:
    return np.clip(clip * (rms / max(level(clip), 1e-9)), -32000, 32000).astype(np.int16)


def street(seconds: float = 12) -> Clip:
    """Traffic-like rumble: noise with most of its energy in the low notes."""
    rng = np.random.default_rng(1)
    n = int(SAMPLE_RATE * seconds)
    spectrum = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SAMPLE_RATE)
    return at_level(np.fft.irfft(spectrum / np.sqrt(np.maximum(f, 50)), n), 1000)


def babble() -> Clip:
    """Other people talking in the room."""
    lines = (
        ("bf_emma", "So I told him the meeting was moved to Thursday, and he never replied."),
        ("am_adam", "Can you pass me the salt please? This soup is really good today."),
        ("af_bella", "We should go to the beach this summer, the kids would love that."),
        ("bm_george", "The match last night was terrible, they lost it in the last minute."),
    )
    clips = [np.tile(at_level(voice(t, w), 1000), 4).astype(np.float64) for w, t in lines]
    n = min(len(c) for c in clips)
    return at_level(np.sum([np.roll(c[:n], i * 9000) for i, c in enumerate(clips)], axis=0), 1000)


def cough() -> Clip:
    rng = np.random.default_rng(2)
    n = int(SAMPLE_RATE * 0.25)
    burst = rng.standard_normal(n) * np.exp(-np.linspace(0, 5, n))
    return at_level(np.concatenate([burst, np.zeros(n // 3), burst]), 5000)


def phone(clip: Clip) -> Clip:
    """What a phone line leaves of a voice: 300-3400 Hz, 8-bit mu-law."""
    spectrum = np.fft.rfft(clip.astype(np.float64))
    f = np.fft.rfftfreq(len(clip), 1 / SAMPLE_RATE)
    spectrum[(f < 300) | (f > 3400)] = 0
    x = np.clip(np.fft.irfft(spectrum, len(clip)) / 32768, -1, 1)
    y = np.round(np.sign(x) * np.log1p(255 * np.abs(x)) / np.log(256) * 127) / 127
    return (np.sign(y) * (np.power(256, np.abs(y)) - 1) / 255 * 32000).astype(np.int16)


# ---------------------------------------------------------------- the caller


class Problem(Exception):
    """The agent did something a caller would be unhappy with."""


class Caller:
    def __init__(self, c: httpx.AsyncClient, agent: str) -> None:
        self._c, self._agent = c, agent
        self._room = rtc.Room()
        self._tasks: list[Any] = []
        self._speech: asyncio.Queue[tuple[Clip, asyncio.Future[tuple[float, float]]]] = (
            asyncio.Queue()
        )
        self._got: list[tuple[float, Clip]] = []  # the agent's sound, with arrival times
        self._sent: list[tuple[float, Clip]] = []
        self.background: Clip | None = None
        self.echo = 0.0  # share of the agent's voice that comes back through the microphone
        self.over_phone = False
        self.gone: float | None = None  # when the line was hung up by the agent
        self.call_id = ""
        self.joined = 0.0
        self.notes: list[str] = []
        self.numbers: dict[str, list[float]] = {}

    # ---- line

    async def ring(self) -> None:
        @self._room.on("track_subscribed")
        def _track(track: rtc.Track, *_: Any) -> None:
            if track.kind == rtc.TrackKind.KIND_AUDIO:
                self._tasks.append(asyncio.ensure_future(self._listen(track)))

        @self._room.on("disconnected")
        def _dropped(*_: Any) -> None:
            self.gone = self.gone or time.perf_counter()

        r = await self._c.post(f"/api/v1/agents/{self._agent}/test-calls", json={})
        r.raise_for_status()
        call = r.json()
        self.call_id = call["call_id"]
        self.joined = time.perf_counter()
        await self._room.connect(call["server_url"], call["token"])
        source = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=100)
        await self._room.local_participant.publish_track(
            rtc.LocalAudioTrack.create_audio_track("mic", source),
            rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
        )
        self._tasks.append(asyncio.ensure_future(self._microphone(source)))

    async def _listen(self, track: rtc.Track) -> None:
        async for ev in rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1):
            self._got.append(
                (time.perf_counter(), np.frombuffer(ev.frame.data, dtype=np.int16).copy())
            )

    async def _microphone(self, source: rtc.AudioSource) -> None:
        position = 0
        while True:
            clip, done = np.zeros(SPF, np.int16), None
            if not self._speech.empty():
                clip, done = self._speech.get_nowait()
                clip = np.pad(clip, (0, -len(clip) % SPF))
            began = time.perf_counter() + source.queued_duration
            for i in range(0, len(clip), SPF):
                frame = clip[i : i + SPF].astype(np.float64)
                if self.background is not None:
                    frame += np.take(self.background, range(position, position + SPF), mode="wrap")
                    position += SPF
                if self.echo and self._got and len(self._got[-1][1]) >= SPF // 2:
                    back = self._got[-1][1][:SPF]
                    frame[: len(back)] += self.echo * back
                out = np.clip(frame, -32000, 32000).astype(np.int16)
                self._sent.append((time.perf_counter(), out))
                await source.capture_frame(rtc.AudioFrame(out.tobytes(), SAMPLE_RATE, 1, SPF))
            if done is not None and not done.done():
                done.set_result((began, time.perf_counter() + source.queued_duration))

    async def say(self, *parts: Clip | str) -> tuple[float, float]:
        """Speak; returns when the first and the last sound left."""
        sounds = [await asyncio.to_thread(voice, p) if isinstance(p, str) else p for p in parts]
        clip = np.concatenate(sounds)
        done: asyncio.Future[tuple[float, float]] = asyncio.get_running_loop().create_future()
        self._speech.put_nowait((phone(clip) if self.over_phone else clip, done))
        return await done

    async def hang_up(self) -> None:
        with contextlib.suppress(Exception):
            await self._room.disconnect()
        for t in self._tasks:
            t.cancel()

    # ---- what the agent did

    def _loud_times(self, since: float, until: float = float("inf")) -> list[float]:
        return [t for t, f in self._got if since <= t < until and np.abs(f).max(initial=0) > LOUD]

    async def agent_speaks(self, since: float, within: float = 25) -> float | None:
        """When the agent first makes a sound after `since`."""
        while time.perf_counter() < since + within and self.gone is None:
            loud = self._loud_times(since)
            if loud:
                return loud[0]
            await asyncio.sleep(0.02)
        return None

    async def agent_finishes(self, quiet: float = 1.2, within: float = 40) -> float:
        """Waits until the agent has been quiet for a moment; returns its last sound."""
        start = time.perf_counter()
        while time.perf_counter() < start + within:
            loud = self._loud_times(start - quiet)
            if self.gone or (time.perf_counter() - (loud[-1] if loud else start) > quiet):
                return loud[-1] if loud else start
            await asyncio.sleep(0.05)
        raise Problem("the agent never stopped talking")

    def stopped(self, since: float, gap: float = 0.6) -> float | None:
        """When the agent fell silent (for `gap`) after `since`; None if it talked on."""
        last = since
        for t in self._loud_times(since):
            if t - last > gap:
                return last
            last = t
        return last if time.perf_counter() - last > gap else None

    async def heard(self, since: float, until: float = float("inf")) -> str:
        frames = [f for t, f in self._got if since <= t < until]
        if not frames or level(np.concatenate(frames)) < 20:
            return ""
        return await asyncio.to_thread(transcribe, mono_wav(np.concatenate(frames), SAMPLE_RATE))

    async def greeting(self) -> None:
        at = await self.agent_speaks(self.joined)
        if at is None:
            raise Problem("no greeting")
        self.measure("greeting", at - self.joined)
        await self.agent_finishes()

    async def ask(self, *parts: Clip | str, expect: str, what: str = "reply") -> str:
        """Ask, wait for the whole answer, and check it."""
        _, end = await self.say(*parts)
        at = await self.agent_speaks(end + 0.1)
        if at is None:
            raise Problem("no reply")
        self.measure(what, at - end)
        await self.agent_finishes()
        return await self.expect(end, expect)

    async def expect(self, since: float, pattern: str) -> str:
        text = await self.heard(since)
        if not re.search(pattern, text, re.IGNORECASE):
            raise Problem(f"expected /{pattern}/, heard {text!r}")
        return text

    def measure(self, what: str, seconds: float) -> None:
        self.numbers.setdefault(what, []).append(seconds)

    async def record(self) -> dict[str, Any]:
        for _ in range(30):
            d: dict[str, Any] = (await self._c.get(f"/api/v1/calls/{self.call_id}")).json()
            if d["status"] not in ("created", "in_progress"):
                break
            await asyncio.sleep(0.5)
        return d

    def save(self, name: str) -> None:
        """Both sides on one time line."""
        tracks = []
        for frames in (self._sent, self._got):
            end = max((t for t, _ in [*self._sent, *self._got]), default=self.joined)
            track = np.zeros(int((end - self.joined + 2) * SAMPLE_RATE), np.int16)
            at = 0
            for t, f in frames:
                at = max(at, int((t - self.joined) * SAMPLE_RATE))
                track[at : at + len(f)] = f[: max(0, len(track) - at)]
                at += len(f)
            tracks.append(track)
        (OUT / "voice").mkdir(parents=True, exist_ok=True)
        for side, track in zip(("caller", "agent"), tracks, strict=True):
            (OUT / "voice" / f"{name}_{side}.wav").write_bytes(mono_wav(track, SAMPLE_RATE))


# ---------------------------------------------------------------- scenarios

CLOSE_TODAY = "Hi, what time do you close on Monday?"
SUNDAY = "What time do you open on Sunday?"
EVERY_DAY = "Please tell me your opening hours for each day of the week, one by one."
IN_TIME = (  # made before the calls, because these must be said at an exact moment
    SUNDAY,
    "Sorry, just tell me, do you have parking?",
    "Wait!",
    "Uh-huh.",
    "Okay.",
    "I'd like to know what time you open",
    "on Sunday.",
    "Can I leave a message for the manager? My number is",
    "nine eight seven six",
    "five four three",
    "two one zero.",
)
EIGHT = r"\b(8|eight|20)\b"
TEN = r"\b(10|ten)( ?am)?\b"


async def questions(c: Caller) -> None:
    """Plain questions: how long is the wait?"""
    await c.greeting()
    await c.ask(CLOSE_TODAY, expect=EIGHT)
    await c.ask("And on Sunday, when do you open?", expect=TEN)
    await c.ask("What is your address?", expect=r"lake|street|12|twelve")
    await c.ask("Do you have parking?", expect=r"park")


async def barge_in(c: Caller) -> None:
    """The caller talks over a long answer: the agent stops and takes the new question."""
    await c.greeting()
    _, end = await c.say(EVERY_DAY)
    if await c.agent_speaks(end + 0.1) is None:
        raise Problem("no reply")
    await asyncio.sleep(1.5)
    began, ended = await c.say("Sorry, just tell me, do you have parking?")
    await asyncio.sleep(0.8)
    stopped = c.stopped(began)
    if stopped is None or stopped > ended + 0.3:
        raise Problem("the agent talked over the caller")
    c.measure("stops talking", stopped - began)
    at = await c.agent_speaks(ended + 0.3)
    if at is None:
        raise Problem("no reply to the interruption")
    c.measure("reply", at - ended)
    await c.agent_finishes()
    await c.expect(ended, "park")


async def short_stop(c: Caller) -> None:
    """One word is enough to stop the agent when the word is "stop" or "wait"."""
    await c.greeting()
    _, end = await c.say(EVERY_DAY)
    if await c.agent_speaks(end + 0.1) is None:
        raise Problem("no reply")
    await asyncio.sleep(1.5)
    began, _ = await c.say("Wait!")
    await asyncio.sleep(3)
    stopped = c.stopped(began)
    if stopped is None or stopped - began > 2.5:
        raise Problem("the agent kept talking after 'wait'")
    c.measure("stops talking", stopped - began)


async def _talks_on(c: Caller, sound: Clip | str) -> None:
    await c.greeting()
    _, end = await c.say(EVERY_DAY)
    if await c.agent_speaks(end + 0.1) is None:
        raise Problem("no reply")
    await asyncio.sleep(1.5)
    began, _ = await c.say(sound)
    await c.agent_finishes(quiet=3)
    stopped = c.stopped(began, gap=0.8)
    text = await c.heard(end)
    if not re.search("sunday|week", text, re.IGNORECASE):
        raise Problem(f"the answer was cut off: {text!r}")
    resumed = c._loud_times((stopped or began) + 0.8)
    if resumed:
        c.notes.append(f"paused for {resumed[0] - (stopped or began):.1f}s, then carried on")


async def uh_huh(c: Caller) -> None:
    """ "Uh-huh" means go on, not stop."""
    await _talks_on(c, "Uh-huh.")


async def okay(c: Caller) -> None:
    """So does "okay"."""
    await _talks_on(c, "Okay.")


async def coughs(c: Caller) -> None:
    """A cough isn't an interruption."""
    await _talks_on(c, cough())


async def over_greeting(c: Caller) -> None:
    """The caller doesn't wait for the greeting to end. Their question still counts."""
    at = await c.agent_speaks(c.joined)
    if at is None:
        raise Problem("no greeting")
    await asyncio.sleep(1)
    _, end = await c.say(SUNDAY)
    await c.agent_finishes(quiet=7)
    await c.expect(end, TEN)


async def stops_greeting(c: Caller) -> None:
    """The caller talks over the greeting: the agent stops and answers."""
    at = await c.agent_speaks(c.joined)
    if at is None:
        raise Problem("no greeting")
    await asyncio.sleep(0.5)
    began, ended = await c.say(SUNDAY)
    await asyncio.sleep(0.5)
    stopped = c.stopped(began)
    if stopped is None or stopped > ended + 0.3:
        raise Problem("the greeting went on over the caller")
    c.measure("stops talking", stopped - began)
    answer = await c.agent_speaks(ended + 0.3)
    if answer is None:
        raise Problem("no reply")
    c.measure("reply", answer - ended)
    await c.agent_finishes()
    said = await c.expect(ended, TEN)
    if not re.search("assistant|AI", said):
        raise Problem(f"cut off before saying it is an AI, and never said it: {said!r}")


async def thinks(c: Caller) -> None:
    """A pause in the middle of a sentence isn't the end of it."""
    await c.greeting()
    began, _ = await c.say("I'd like to know what time you open")
    await asyncio.sleep(1.0)
    _, end = await c.say("on Sunday.")
    c_early = [t for t in c._loud_times(began, end)]
    at = await c.agent_speaks(end + 0.1)
    if at is None:
        raise Problem("no reply")
    await c.agent_finishes(quiet=2.5)
    await c.expect(end, TEN)
    if c_early:
        raise Problem("the agent spoke during the caller's pause")


async def reads_number(c: Caller) -> None:
    """A phone number is read out in groups, with pauses."""
    await c.greeting()
    await c.say("Can I leave a message for the manager? My number is")
    await asyncio.sleep(0.3)
    began, _ = await c.say("nine eight seven six")
    await asyncio.sleep(0.7)
    await c.say("five four three")
    await asyncio.sleep(0.7)
    _, end = await c.say("two one zero.")
    if c._loud_times(began, end):
        raise Problem("the agent cut in while the number was being read out")
    if await c.agent_speaks(end + 0.1) is None:
        raise Problem("no reply")
    await c.agent_finishes()
    await c.hang_up()
    said = " ".join(t["text"] for t in (await c.record())["transcript"] if t["role"] == "caller")
    words = "zero one two three four five six seven eight nine".split()
    for i, w in enumerate(words):
        said = re.sub(rf"\b{w}\b", str(i), said, flags=re.IGNORECASE)
    said = re.sub(r"\btoo?\b(?= ?\d)", "2", said)  # the platform corrects this (clean_transcript)
    if "9876543210" not in re.sub(r"\D", "", said):
        raise Problem(f"the number was heard as {said!r}")


async def silent(c: Caller) -> None:
    """Nobody speaks: the agent asks, asks again, says goodbye and hangs up."""
    await c.greeting()
    last = time.perf_counter()
    for what in ("first 'are you still there'", "second", "goodbye"):
        at = await c.agent_speaks(last, within=30)
        if at is None:
            raise Problem(f"silence instead of the {what}")
        c.measure(what, at - last)
        last = await c.agent_finishes() + 0.3
    while c.gone is None and time.perf_counter() < last + 10:  # noqa: ASYNC110
        await asyncio.sleep(0.1)
    if c.gone is None:
        raise Problem("the line was not hung up")
    if (reason := (await c.record())["end_reason"]) != "silence_timeout":
        raise Problem(f"recorded as {reason}")


async def comes_back(c: Caller) -> None:
    """The caller was away for a moment and answers "are you still there?"."""
    await c.greeting()
    start = time.perf_counter()
    if await c.agent_speaks(start, within=20) is None:
        raise Problem("the agent never asked")
    await c.agent_finishes()
    await c.ask("Yes, sorry. When do you open on Sunday?", expect=TEN)


def noisy(sound: Callable[[], Clip], snr_db: float) -> Callable[[Caller], Awaitable[None]]:
    async def run(c: Caller) -> None:
        c.background = at_level(sound(), level(voice(SUNDAY)) / 10 ** (snr_db / 20))
        await c.greeting()
        await c.ask(SUNDAY, expect=TEN)
        await c.ask("Do you have parking?", expect=r"park")

    run.__doc__ = f"Background noise {snr_db:.0f} dB quieter than the caller."
    return run


def only_noise(sound: Callable[[], Clip], snr_db: float) -> Callable[[Caller], Awaitable[None]]:
    async def run(c: Caller) -> None:
        c.background = at_level(sound(), level(voice(SUNDAY)) / 10 ** (snr_db / 20))
        await c.greeting()
        await asyncio.sleep(8)
        await c.hang_up()
        said = [t["text"] for t in (await c.record())["transcript"] or [] if t["role"] == "caller"]
        if said:
            raise Problem(f"noise was taken for the caller: {said}")

    run.__doc__ = "The caller is quiet but the room isn't: the agent must not answer the room."
    return run


async def phone_line(c: Caller) -> None:
    """The caller's voice after a phone line has been at it."""
    c.over_phone = True
    await questions(c)


async def speakerphone(c: Caller) -> None:
    """The agent hears itself back through the caller's speaker, 20 dB down."""
    c.echo = 0.1
    await c.greeting()
    _, end = await c.say(EVERY_DAY)
    if await c.agent_speaks(end + 0.1) is None:
        raise Problem("no reply")
    await c.agent_finishes(quiet=2.5)
    await c.expect(end, "sunday|week")
    await c.ask("Do you have parking?", expect=r"park")


async def quiet_voice(c: Caller) -> None:
    """Someone who speaks softly, or holds the phone badly."""
    await c.greeting()
    await c.ask((voice(SUNDAY) * 0.12).astype(np.int16), expect=TEN)


SCENARIOS: dict[str, Callable[[Caller], Awaitable[None]]] = {
    "questions": questions,
    "barge_in": barge_in,
    "short_stop": short_stop,
    "uh_huh": uh_huh,
    "okay": okay,
    "coughs": coughs,
    "over_greeting": over_greeting,
    "stops_greeting": stops_greeting,
    "thinks": thinks,
    "reads_number": reads_number,
    "silent": silent,
    "comes_back": comes_back,
    "street_15": noisy(street, 15),
    "street_5": noisy(street, 5),
    "people_15": noisy(babble, 15),
    "people_10": noisy(babble, 10),
    "only_street": only_noise(street, 5),
    "only_people": only_noise(babble, 15),
    "phone_line": phone_line,
    "speakerphone": speakerphone,
    "quiet_voice": quiet_voice,
}


async def make_agent(c: httpx.AsyncClient) -> str:
    agent = (await c.post("/api/v1/agents", json={"name": "Voice test"})).json()["id"]
    draft = (await c.get(f"/api/v1/agents/{agent}/configuration")).json()
    cfg = draft["config"]
    days = ("mon", "tue", "wed", "thu", "fri", "sat")
    cfg["business"]["hours"] = {d: [{"open": "08:00", "close": "20:00"}] for d in days}
    cfg["business"]["hours"]["sun"] = [{"open": "10:00", "close": "14:00"}]
    cfg["business"]["address"] = "12 Lake Street"
    cfg["advanced"]["extra_instructions"] = "There is free parking behind the building."
    cfg["greeting"] = "Hi, thanks for calling Sunrise Cafe. How can I help?"
    body = {"revision": draft["revision"], "config": cfg}
    r = await c.put(f"/api/v1/agents/{agent}/configuration", json=body)
    if r.is_error:
        raise SystemExit(r.text)
    (await c.post(f"/api/v1/agents/{agent}/versions", json={})).raise_for_status()
    return str(agent)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenarios", nargs="*", help=f"from: {', '.join(SCENARIOS)}")
    ap.add_argument("--times", type=int, default=1)
    args = ap.parse_args()
    c = await sign_in()
    agent = await make_agent(c)
    babble()  # made by the speech service: not while a call is on
    for text in IN_TIME:
        voice(text)
    numbers: dict[str, list[float]] = {}
    parts: dict[str, list[float]] = {}
    passed = total = 0
    for name in args.scenarios or SCENARIOS:
        for n in range(args.times):
            caller, problem = Caller(c, agent), None
            try:
                await caller.ring()
                await SCENARIOS[name](caller)
            except Problem as exc:
                problem = str(exc)
            await caller.hang_up()
            record = await caller.record()
            for ev in record["timeline"]:
                for k, v in ev["data"].items() if ev["type"] == "turn_timing" else ():
                    if k.endswith("_ms"):
                        parts.setdefault(k, []).append(v / 1000)
            for k, values in caller.numbers.items():
                numbers.setdefault(k, []).extend(values)
            total += 1
            passed += problem is None
            took = ", ".join(
                f"{k} {'/'.join(f'{x:.1f}' for x in v)}s" for k, v in caller.numbers.items()
            )
            print(f"{'ok  ' if problem is None else 'FAIL'} {name:14} {problem or ''} [{took}]")
            for note in caller.notes:
                print(f"       {note}")
            if problem is not None:
                caller.save(f"{name}_{n + 1}")
                for t in record["transcript"] or []:
                    print(f"       {t['role']:>9}: {t['text']}")
            await asyncio.sleep(1)
    print(f"\n{passed} of {total} passed")
    for title, values in (("heard by the caller", numbers), ("measured in the worker", parts)):
        print(f"\n{title}:")
        for k, v in sorted(values.items()):
            print(f"  {k:30} median {statistics.median(v):.2f}s, slowest {max(v):.2f}s ({len(v)})")
    await c.aclose()


if __name__ == "__main__":
    asyncio.run(main())
