"""End-to-end test of 3.4 over real SIP: the agent calls a person, a caller asks for a human
(transfer), and both calls are recorded.

Everything stays on this PC: the "carrier" is LiveKit's own SIP service (calls to
127.0.0.1:5060 come back in as if from a carrier). The "person" is this script, listening
in a room that a test-only trunk routes the dialled number to.

Needs: docker compose --profile speech --profile recording up -d, the API, the worker, Ollama.

  uv run python scripts/e2e_phone_features.py
"""

from __future__ import annotations

import asyncio
import secrets
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from e2e_voice_call import API, OUT, SAMPLE_RATE, synthesize, to_wav, transcribe
from livekit import api as lkapi
from livekit import rtc

from voice_platform.shared.config import get_settings

BUSINESS_NUMBER = "+919800000001"
PERSON_NUMBER = "+919833344455"  # who the agent calls (this script answers)
CALLER_NUMBER = "+919811122233"  # who calls the business
HUMAN_DESK = "+919822233344"  # the agent's transfer number
FRAME_MS = 20
SIP_USER, SIP_PASS = "sunrise-demo", secrets.token_urlsafe(16)
RECORDINGS = Path(__file__).resolve().parent.parent / ".recordings"


def business() -> tuple[httpx.Client, dict[str, str], str]:
    c = httpx.Client(base_url=API, timeout=30)
    creds = {"email": "demo-owner@example.com", "password": "demo-password-123"}
    s = c.post("/api/v1/auth/login", json=creds)
    if s.status_code == 401:
        s = c.post(
            "/api/v1/auth/signup",
            json={**creds, "full_name": "Demo Owner", "organization_name": "Sunrise Cafe"},
        )
    s.raise_for_status()
    h = {"x-csrf-token": s.json()["csrf_token"]}
    c.patch("/api/v1/organizations/current", json={"timezone": "Asia/Kolkata"}, headers=h)

    agent = c.post("/api/v1/agents", json={"name": "Phone desk"}, headers=h).json()
    draft = c.get(f"/api/v1/agents/{agent['id']}/configuration").json()
    cfg = draft["config"]
    cfg["business"]["hours"] = {
        d: [{"open": "08:00", "close": "20:00"}]
        for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    }
    cfg["business"]["name"] = "Sunrise Cafe"
    cfg["greeting"] = "Hi, thanks for calling Sunrise Cafe. How can I help?"
    cfg["safety"]["recording_notice"] = "This call is recorded."
    cfg["escalation"]["transfer_number"] = HUMAN_DESK
    c.put(
        f"/api/v1/agents/{agent['id']}/configuration",
        json={"revision": draft["revision"], "config": cfg},
        headers=h,
    ).raise_for_status()
    v = c.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=h).json()
    c.post(f"/api/v1/agents/{agent['id']}/versions/{v['id']}/publish", headers=h).raise_for_status()

    for n in c.get("/api/v1/phone-numbers").json()["data"]:
        if n["e164"] == BUSINESS_NUMBER:
            c.delete(f"/api/v1/phone-numbers/{n['id']}", headers=h).raise_for_status()
    carrier = c.post(
        "/api/v1/carriers",
        json={
            "name": "Local SIP (test carrier)",
            "provider": "other",
            "auth_username": SIP_USER,
            "auth_password": SIP_PASS,
            "outbound_address": "127.0.0.1:5060",
        },
        headers=h,
    ).json()
    number = c.post(
        "/api/v1/phone-numbers",
        json={"carrier_id": carrier["id"], "e164": BUSINESS_NUMBER, "agent_id": agent["id"]},
        headers=h,
    ).json()
    assert number["status"] == "active" and number["can_call_out"], number
    return c, h, number["id"]


class Ear:
    """Joins a room as a person on the phone: records what it hears, speaks prepared audio."""

    def __init__(self) -> None:
        self.room = rtc.Room()
        self.received: list[np.ndarray] = []
        self.first_audio_at: list[float] = []
        self.heard = asyncio.Event()
        self.room.on("track_subscribed", self._on_track)

    def _on_track(self, track: rtc.Track, *_: Any) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            self.heard.set()
            asyncio.ensure_future(self._record(track))

    async def _record(self, track: rtc.Track) -> None:
        async for ev in rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1):
            data = np.frombuffer(ev.frame.data, dtype=np.int16)
            if np.abs(data).max(initial=0) > 300 and not self.first_audio_at:
                self.first_audio_at.append(time.perf_counter())
            self.received.append(data.copy())

    async def join(self, url: str, token: str) -> None:
        await self.room.connect(url, token)
        self.source = rtc.AudioSource(SAMPLE_RATE, 1)
        await self.room.local_participant.publish_track(
            rtc.LocalAudioTrack.create_audio_track("mic", self.source),
            rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
        )

    async def send(self, samples: np.ndarray) -> None:
        spf = SAMPLE_RATE * FRAME_MS // 1000
        for i in range(0, len(samples), spf):
            chunk = samples[i : i + spf]
            if len(chunk) < spf:
                chunk = np.pad(chunk, (0, spf - len(chunk)))
            await self.source.capture_frame(rtc.AudioFrame(chunk.tobytes(), SAMPLE_RATE, 1, spf))

    async def wait_for_speech(self, wait_s: float = 45) -> None:
        end = time.monotonic() + wait_s
        while not self.first_audio_at and time.monotonic() < end:
            await self.silence(0.2)

    async def silence(self, seconds: float) -> None:
        await self.send(np.zeros(int(SAMPLE_RATE * seconds), dtype=np.int16))

    def take(self) -> np.ndarray:
        out = np.concatenate(self.received) if self.received else np.zeros(1, np.int16)
        self.received.clear()
        self.first_audio_at.clear()
        return out


def token(key: str, secret: str, room: str, identity: str) -> str:
    return (
        lkapi.AccessToken(key, secret)
        .with_identity(identity)
        .with_grants(lkapi.VideoGrants(room_join=True, room=room))
        .to_jwt()
    )


async def wait_call(
    c: httpx.Client, call_id: str, done: set[str], wait_s: float = 30
) -> dict[str, Any]:
    end = time.monotonic() + wait_s
    while True:
        d = c.get(f"/api/v1/calls/{call_id}").json()
        if d["status"] in done or time.monotonic() > end:
            return d
        await asyncio.sleep(1)


async def wait_recording(c: httpx.Client, call_id: str, wait_s: float = 60) -> dict[str, Any]:
    end = time.monotonic() + wait_s
    while True:
        r = c.get(f"/api/v1/calls/{call_id}/recording")
        if r.status_code == 200 and r.json()["status"] in ("ready", "failed"):
            return r.json()
        if time.monotonic() > end:
            return r.json() if r.status_code == 200 else {"status": f"http {r.status_code}"}
        await asyncio.sleep(2)


async def outbound_test(
    lk: lkapi.LiveKitAPI,
    c: httpx.Client,
    h: dict[str, str],
    number_id: str,
    url: str,
    key: str,
    secret: str,
) -> bool:
    print("\n=== 1. The agent calls a person ===")
    person_room = f"person-{secrets.token_hex(4)}"
    # Test-only: the person's phone line. Calls to PERSON_NUMBER land in person_room.
    trunk = await lk.sip.create_inbound_trunk(
        lkapi.CreateSIPInboundTrunkRequest(
            trunk=lkapi.SIPInboundTrunkInfo(
                name="e2e-person",
                numbers=[PERSON_NUMBER],
                auth_username=SIP_USER,
                auth_password=SIP_PASS,
            )
        )
    )
    rule = await lk.sip.create_dispatch_rule(
        lkapi.CreateSIPDispatchRuleRequest(
            dispatch_rule=lkapi.SIPDispatchRuleInfo(
                name="e2e-person",
                trunk_ids=[trunk.sip_trunk_id],
                rule=lkapi.SIPDispatchRule(
                    dispatch_rule_direct=lkapi.SIPDispatchRuleDirect(room_name=person_room)
                ),
            )
        )
    )
    ear = Ear()
    try:
        await ear.join(url, token(key, secret, person_room, "person"))
        r = c.post(
            "/api/v1/calls/outbound",
            headers=h,
            json={"phone_number_id": number_id, "to": PERSON_NUMBER, "consent_confirmed": True},
        )
        print("POST /calls/outbound ->", r.status_code, r.json())
        call_id = r.json()["call_id"]
        await asyncio.wait_for(ear.heard.wait(), timeout=45)
        await ear.wait_for_speech()
        await ear.silence(9)
        greeting = ear.take()
        await ear.send(synthesize("Oh hi. What time do you close today?"))
        await ear.silence(15)
        reply = ear.take()
        await ear.room.disconnect()
        await lk.room.delete_room(lkapi.DeleteRoomRequest(room=person_room))  # person hangs up
    finally:
        await lk.sip.delete_dispatch_rule(
            lkapi.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=rule.sip_dispatch_rule_id)
        )
        await lk.sip.delete_trunk(lkapi.DeleteSIPTrunkRequest(sip_trunk_id=trunk.sip_trunk_id))
    g, rp = transcribe(to_wav(greeting, SAMPLE_RATE)), transcribe(to_wav(reply, SAMPLE_RATE))
    (OUT / "outbound_greeting.wav").write_bytes(to_wav(greeting, SAMPLE_RATE))
    print(f"person heard: {g!r}")
    print(f"agent reply:  {rp!r}")
    d = await wait_call(c, call_id, {"completed", "failed", "transferred"})
    print(
        f"call record: {d['direction']}/{d['channel']} {d['status']} {d['end_reason']} turns={d['turns']}"
    )
    print("timeline:", [e["type"] for e in d["timeline"]])
    rec = await wait_recording(c, call_id)
    print("recording:", rec)
    ok = (
        "sunrise" in g.lower()
        and "calling" in g.lower()
        and "recorded" in g.lower()
        and bool(rp)
        and d["status"] == "completed"
        and rec.get("status") == "ready"
    )
    if rec.get("status") == "ready":
        audio = c.get(rec["audio_url"])
        (OUT / "outbound_recording.ogg").write_bytes(audio.content)
        print(f"recording audio: {len(audio.content)} bytes, {audio.headers['content-type']}")
    print("OUTBOUND:", "PASS" if ok else "FAIL")
    return ok


async def transfer_test(
    lk: lkapi.LiveKitAPI, c: httpx.Client, url: str, key: str, secret: str
) -> bool:
    print("\n=== 2. A caller asks for a person (transfer) ===")
    caller_room = f"caller-{secrets.token_hex(4)}"
    out = await lk.sip.create_outbound_trunk(
        lkapi.CreateSIPOutboundTrunkRequest(
            trunk=lkapi.SIPOutboundTrunkInfo(
                name="e2e-fake-carrier",
                address="127.0.0.1:5060",
                numbers=[CALLER_NUMBER],
                auth_username=SIP_USER,
                auth_password=SIP_PASS,
            )
        )
    )
    ear = Ear()
    try:
        await ear.join(url, token(key, secret, caller_room, "caller"))
        await lk.sip.create_sip_participant(
            lkapi.CreateSIPParticipantRequest(
                sip_trunk_id=out.sip_trunk_id,
                sip_call_to=BUSINESS_NUMBER,
                room_name=caller_room,
                participant_identity="phone-line",
                wait_until_answered=True,
            )
        )
        await asyncio.wait_for(ear.heard.wait(), timeout=30)
        await ear.silence(10)
        ear.take()
        await ear.send(synthesize("Can I speak to a real person please?"))
        await ear.silence(20)
        after = ear.take()
        await ear.room.disconnect()
        await lk.room.delete_room(lkapi.DeleteRoomRequest(room=caller_room))
    finally:
        await lk.sip.delete_trunk(lkapi.DeleteSIPTrunkRequest(sip_trunk_id=out.sip_trunk_id))
    heard = transcribe(to_wav(after, SAMPLE_RATE))
    print(f"caller heard: {heard!r}")
    calls = c.get("/api/v1/calls").json()["data"]
    call = next(x for x in calls if x["direction"] == "inbound")
    d = await wait_call(c, call["id"], {"completed", "failed", "transferred"})
    kinds = [e["type"] for e in d["timeline"]]
    print(f"call record: {d['status']} {d['end_reason']}; timeline: {kinds}")
    ok = "transfer_started" in kinds and ("transferred" in kinds or "transfer_failed" in kinds)
    print(
        "TRANSFER ATTEMPT:",
        "PASS" if ok else "FAIL",
        "(carrier accepted the transfer)"
        if "transferred" in kinds
        else "(this test carrier refused the hand-over; the caller was offered a message)",
    )
    return ok


async def main() -> None:
    s = get_settings()
    OUT.mkdir(exist_ok=True)
    url = s.livekit_url
    key, secret = s.livekit_api_key, s.livekit_api_secret.get_secret_value()
    c, h, number_id = business()
    async with lkapi.LiveKitAPI(url.replace("ws://", "http://"), key, secret) as lk:
        a = await outbound_test(lk, c, h, number_id, url, key, secret)
        b = await transfer_test(lk, c, url, key, secret)
    c.delete(f"/api/v1/phone-numbers/{number_id}", headers=h)
    print("\nRESULT:", "PASS" if a and b else "FAIL")


if __name__ == "__main__":
    asyncio.run(main())
