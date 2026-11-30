"""End-to-end knowledge test over a real SIP call: upload a document, then ask the agent a
question only that document can answer.

Needs the same services as e2e_phone_call.py (API with its knowledge worker, the agent
worker, Ollama, docker compose --profile speech).

  uv run python scripts/e2e_knowledge_call.py
"""

from __future__ import annotations

import asyncio
import secrets
import time

import httpx
from e2e_phone_features import (
    BUSINESS_NUMBER,
    CALLER_NUMBER,
    SAMPLE_RATE,
    SIP_PASS,
    SIP_USER,
    Ear,
    token,
    wait_call,
)
from e2e_voice_call import API, OUT, synthesize, to_wav, transcribe
from livekit import api as lkapi

from voice_platform.shared.config import get_settings

CAFE_INFO = """# Sunrise Cafe: menu and visitor information

## Menu
Masala dosa costs 120 rupees. Filter coffee costs 40 rupees.
The paneer thali costs 250 rupees and is served only at lunch.

## Parking
Free parking is available behind the building, next to the bakery.
"""


def setup() -> tuple[httpx.Client, dict[str, str], str]:
    c = httpx.Client(base_url=API, timeout=30)
    creds = {"email": "demo-owner@example.com", "password": "demo-password-123"}
    s = c.post("/api/v1/auth/login", json=creds)
    s.raise_for_status()
    h = {"x-csrf-token": s.json()["csrf_token"]}

    kb = c.post("/api/v1/knowledge-bases", json={"name": "Cafe info"}, headers=h).json()
    doc = c.post(
        f"/api/v1/knowledge-bases/{kb['id']}/documents",
        files={
            "file": (f"cafe-info-{secrets.token_hex(3)}.md", CAFE_INFO.encode(), "text/markdown")
        },
        headers=h,
    ).json()
    t0 = time.monotonic()
    while doc["status"] in ("pending", "processing") and time.monotonic() - t0 < 60:
        time.sleep(1)
        doc = c.get(f"/api/v1/knowledge-documents/{doc['id']}").json()
    print(
        f"document {doc['status']} in {time.monotonic() - t0:.1f}s, {doc['chunk_count']} passages"
    )
    assert doc["status"] == "indexed", doc

    agent = c.post("/api/v1/agents", json={"name": "Knowledge desk"}, headers=h).json()
    draft = c.get(f"/api/v1/agents/{agent['id']}/configuration").json()
    cfg = draft["config"]
    cfg["business"]["name"] = "Sunrise Cafe"
    cfg["greeting"] = "Hi, thanks for calling Sunrise Cafe. How can I help?"
    cfg["knowledge_base_ids"] = [kb["id"]]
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
        json={"name": "Local SIP (test)", "auth_username": SIP_USER, "auth_password": SIP_PASS},
        headers=h,
    ).json()
    number = c.post(
        "/api/v1/phone-numbers",
        json={"carrier_id": carrier["id"], "e164": BUSINESS_NUMBER, "agent_id": agent["id"]},
        headers=h,
    ).json()
    assert number["status"] == "active", number
    return c, h, number["id"]


async def main() -> None:
    s = get_settings()
    OUT.mkdir(exist_ok=True)
    key, secret = s.livekit_api_key, s.livekit_api_secret.get_secret_value()
    c, h, number_id = setup()
    questions = [
        ("How much is a masala dosa?", "120"),
        ("Can I leave my car somewhere nearby?", "parking"),  # meaning, not shared words
    ]
    room = f"caller-{secrets.token_hex(4)}"
    heard: list[str] = []
    async with lkapi.LiveKitAPI(s.livekit_url.replace("ws://", "http://"), key, secret) as lk:
        out = await lk.sip.create_outbound_trunk(
            lkapi.CreateSIPOutboundTrunkRequest(
                trunk=lkapi.SIPOutboundTrunkInfo(
                    name="e2e-knowledge", address="127.0.0.1:5060", numbers=[CALLER_NUMBER],
                    auth_username=SIP_USER, auth_password=SIP_PASS,
                )
            )
        )  # fmt: skip
        ear = Ear()
        try:
            await ear.join(s.livekit_url, token(key, secret, room, "caller"))
            await lk.sip.create_sip_participant(
                lkapi.CreateSIPParticipantRequest(
                    sip_trunk_id=out.sip_trunk_id, sip_call_to=BUSINESS_NUMBER, room_name=room,
                    participant_identity="phone-line", wait_until_answered=True,
                )
            )  # fmt: skip
            await asyncio.wait_for(ear.heard.wait(), timeout=30)
            await ear.wait_for_speech()
            await ear.silence(8)
            ear.take()
            for q, _ in questions:
                await ear.send(synthesize(q))
                await ear.silence(14)
                answer = transcribe(to_wav(ear.take(), SAMPLE_RATE))
                heard.append(answer)
                print(f"Q: {q}\nA: {answer!r}")
            await ear.room.disconnect()
            await lk.room.delete_room(lkapi.DeleteRoomRequest(room=room))
        finally:
            await lk.sip.delete_trunk(lkapi.DeleteSIPTrunkRequest(sip_trunk_id=out.sip_trunk_id))
    calls = c.get("/api/v1/calls").json()["data"]
    call = next(x for x in calls if x["direction"] == "inbound")
    d = await wait_call(c, call["id"], {"completed", "failed"})
    searches = [e["data"] for e in d["timeline"] if e["type"] == "knowledge_search"]
    print("knowledge searches:", searches)
    c.delete(f"/api/v1/phone-numbers/{number_id}", headers=h)
    ok = all(word in a.lower() for (_, word), a in zip(questions, heard, strict=True))
    print("RESULT:", "PASS" if ok else "FAIL")


if __name__ == "__main__":
    asyncio.run(main())
