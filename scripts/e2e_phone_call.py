"""End-to-end phone test: a real SIP call to a business number, answered by the agent.

No carrier account or softphone needed: LiveKit's own SIP service places the call to itself
(an outbound trunk pointing at the local SIP port), so the call arrives exactly as one from
a business's carrier would: SIP INVITE with digest auth -> inbound trunk for the number ->
dispatch rule -> agent worker -> number's agent and published version.

Needs: docker compose --profile speech up -d, the API on :8000, the agent worker and Ollama.

  uv run python scripts/e2e_phone_call.py

The caller side joins a separate LiveKit room that holds the outgoing leg, speaks a question
(synthesised voice) and records what comes back down the phone line (8 kHz G.711 audio).
"""

from __future__ import annotations

import asyncio
import secrets
import time

import httpx
import numpy as np
from e2e_voice_call import API, OUT, SAMPLE_RATE, synthesize, to_wav, transcribe
from livekit import api as lkapi
from livekit import rtc

from voice_platform.shared.config import get_settings

BUSINESS_NUMBER = "+919800000001"  # demo number; a real one comes from the business's carrier
CALLER_NUMBER = "+919811122233"
FRAME_MS = 20


def setup_business(sip_user: str, sip_password: str) -> tuple[httpx.Client, dict[str, str], str]:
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

    agent = c.post("/api/v1/agents", json={"name": "Phone desk"}, headers=h).json()
    draft = c.get(f"/api/v1/agents/{agent['id']}/configuration").json()
    cfg = draft["config"]
    cfg["business"]["hours"] = {
        d: [{"open": "08:00", "close": "20:00"}]
        for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    }
    cfg["greeting"] = "Hi, thanks for calling Sunrise Cafe. How can I help?"
    c.put(
        f"/api/v1/agents/{agent['id']}/configuration",
        json={"revision": draft["revision"], "config": cfg},
        headers=h,
    ).raise_for_status()
    v = c.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=h).json()
    c.post(f"/api/v1/agents/{agent['id']}/versions/{v['id']}/publish", headers=h).raise_for_status()

    # Disconnect the demo number if an earlier run left it connected.
    for n in c.get("/api/v1/phone-numbers").json()["data"]:
        if n["e164"] == BUSINESS_NUMBER:
            c.delete(f"/api/v1/phone-numbers/{n['id']}", headers=h).raise_for_status()
    carrier = c.post(
        "/api/v1/carriers",
        json={
            "name": "Demo softphone",
            "provider": "softphone",
            "auth_username": sip_user,
            "auth_password": sip_password,
        },
        headers=h,
    ).json()
    number = c.post(
        "/api/v1/phone-numbers",
        json={
            "carrier_id": carrier["id"],
            "e164": BUSINESS_NUMBER,
            "label": "Main line",
            "agent_id": agent["id"],
        },
        headers=h,
    ).json()
    assert number["status"] == "active", number
    print(f"business number {BUSINESS_NUMBER} -> agent {agent['id']} (status {number['status']})")
    return c, h, number["id"]


async def main() -> None:
    settings = get_settings()
    OUT.mkdir(exist_ok=True)
    sip_user, sip_password = "sunrise-demo", secrets.token_urlsafe(16)
    c, h, number_id = setup_business(sip_user, sip_password)
    question = synthesize("Hi, what time do you close today?")

    url = settings.livekit_url.replace("ws://", "http://")
    key, secret = settings.livekit_api_key, settings.livekit_api_secret.get_secret_value()
    caller_room = f"caller-{secrets.token_hex(4)}"
    async with lkapi.LiveKitAPI(url, key, secret) as lk:
        # The "carrier" side: dial the business number through the local SIP service.
        out_trunk = await lk.sip.create_outbound_trunk(
            lkapi.CreateSIPOutboundTrunkRequest(
                trunk=lkapi.SIPOutboundTrunkInfo(
                    name="e2e-fake-carrier",
                    address="127.0.0.1:5060",
                    numbers=[CALLER_NUMBER],
                    auth_username=sip_user,
                    auth_password=sip_password,
                )
            )
        )
        try:
            room = rtc.Room()
            received: list[np.ndarray] = []
            first_audio_at: list[float] = []
            heard = asyncio.Event()

            async def record(track: rtc.Track) -> None:
                stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=1)
                async for ev in stream:
                    data = np.frombuffer(ev.frame.data, dtype=np.int16)
                    if np.abs(data).max(initial=0) > 300 and not first_audio_at:
                        first_audio_at.append(time.perf_counter())
                    received.append(data.copy())

            @room.on("track_subscribed")
            def _on_track(track: rtc.Track, *_: object) -> None:
                if track.kind == rtc.TrackKind.KIND_AUDIO:
                    heard.set()
                    asyncio.ensure_future(record(track))

            token = (
                lkapi.AccessToken(key, secret)
                .with_identity("caller-mouth")
                .with_grants(lkapi.VideoGrants(room_join=True, room=caller_room))
                .to_jwt()
            )
            await room.connect(settings.livekit_url, token)
            source = rtc.AudioSource(SAMPLE_RATE, 1)
            await room.local_participant.publish_track(
                rtc.LocalAudioTrack.create_audio_track("caller-mic", source),
                rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
            )
            t0 = time.perf_counter()
            await lk.sip.create_sip_participant(
                lkapi.CreateSIPParticipantRequest(
                    sip_trunk_id=out_trunk.sip_trunk_id,
                    sip_call_to=BUSINESS_NUMBER,
                    room_name=caller_room,
                    participant_identity="phone-line",
                    wait_until_answered=True,
                )
            )
            print(f"phone call answered after {time.perf_counter() - t0:.1f}s")
            spf = SAMPLE_RATE * FRAME_MS // 1000

            async def send(samples: np.ndarray) -> None:
                for i in range(0, len(samples), spf):
                    chunk = samples[i : i + spf]
                    if len(chunk) < spf:
                        chunk = np.pad(chunk, (0, spf - len(chunk)))
                    await source.capture_frame(rtc.AudioFrame(chunk.tobytes(), SAMPLE_RATE, 1, spf))

            async def silence(seconds: float) -> None:
                await send(np.zeros(int(SAMPLE_RATE * seconds), dtype=np.int16))

            await asyncio.wait_for(heard.wait(), timeout=30)
            await silence(10)  # greeting
            greeting = np.concatenate(received) if received else np.zeros(1, np.int16)
            received.clear()
            first_audio_at.clear()
            await send(question)
            spoke_at = time.perf_counter()
            await silence(15)
            reply = np.concatenate(received) if received else np.zeros(1, np.int16)
            await room.disconnect()
            # Hang up: removing the caller's room drops the phone leg, which sends SIP BYE.
            await lk.room.delete_room(lkapi.DeleteRoomRequest(room=caller_room))
        finally:
            await lk.sip.delete_trunk(
                lkapi.DeleteSIPTrunkRequest(sip_trunk_id=out_trunk.sip_trunk_id)
            )

    (OUT / "phone_greeting.wav").write_bytes(to_wav(greeting, SAMPLE_RATE))
    (OUT / "phone_reply.wav").write_bytes(to_wav(reply, SAMPLE_RATE))
    g_text = transcribe(to_wav(greeting, SAMPLE_RATE))
    r_text = transcribe(to_wav(reply, SAMPLE_RATE))
    latency = (first_audio_at[0] - spoke_at) if first_audio_at else None
    print(f"agent greeting heard over the phone line: {g_text!r}")
    print(f"agent reply heard over the phone line:    {r_text!r}")
    print(
        "caller stops speaking -> first agent audio: "
        + (f"{latency:.2f}s" if latency is not None else "no reply audio")
    )

    calls = c.get("/api/v1/calls").json()["data"]
    call = next(x for x in calls if x["direction"] == "inbound")
    for _ in range(20):  # the hang-up reaches the agent and the call record is closed
        detail = c.get(f"/api/v1/calls/{call['id']}").json()
        if detail["status"] != "in_progress":
            break
        await asyncio.sleep(1)
    print(
        f"call record: direction={detail['direction']} channel={detail['channel']} "
        f"status={detail['status']} turns={detail['turns']} end_reason={detail['end_reason']}"
    )
    c.delete(f"/api/v1/phone-numbers/{number_id}", headers=h)
    ok = (
        "sunrise" in g_text.lower()
        and bool(r_text)
        and detail["turns"] >= 1
        and detail["channel"] == "phone"
        and detail["status"] == "completed"
    )
    print("RESULT:", "PASS" if ok else "FAIL")


if __name__ == "__main__":
    asyncio.run(main())
