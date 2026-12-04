"""Set up a local softphone demo: call your agent from MicroSIP (or Zoiper) on this PC.

  uv run python scripts/demo_softphone_setup.py              # general receptionist
  uv run python scripts/demo_softphone_setup.py restaurant   # table bookings

Creates (or refreshes) a published "Sunrise Cafe" agent on the local demo account, a
"Local softphone" carrier and the demo business number +919800000001, then prints what to
dial. Needs the API on :8000, the worker, docker compose --profile speech up -d, Ollama.

  uv run python scripts/demo_softphone_setup.py

The SIP port is bound to this PC only (127.0.0.1), and the carrier accepts calls only from
Docker's private network addresses, which is where calls from this PC arrive from. No
password is needed for this local demo; a real carrier always uses one.
"""

from __future__ import annotations

import sys

import httpx

API = "http://127.0.0.1:8000"
DEMO_NUMBER = "+919800000001"
LOCAL_ADDRESSES = ["127.0.0.1/32", "172.16.0.0/12", "192.168.0.0/16", "10.0.0.0/8"]


def main() -> None:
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

    restaurant = "restaurant" in sys.argv[1:]
    if restaurant:  # table bookings: the built-in calendar takes them, the test outbox texts
        have = {i["provider"] for i in c.get("/api/v1/integrations").json()}
        for provider in ("native_calendar", "local_outbox"):
            if provider not in have:
                c.post(
                    "/api/v1/integrations", json={"provider": provider}, headers=h
                ).raise_for_status()
    agent = c.post(
        "/api/v1/agents",
        json={
            "name": "Sunrise Cafe bookings" if restaurant else "Softphone demo",
            "template_key": "restaurant_receptionist" if restaurant else "generic_receptionist",
        },
        headers=h,
    ).json()
    draft = c.get(f"/api/v1/agents/{agent['id']}/configuration").json()
    cfg = draft["config"]
    cfg["business"]["name"] = "Sunrise Cafe"
    cfg["business"]["hours"] = {
        d: [
            {"open": "11:00", "close": "23:00"}
            if restaurant
            else {"open": "08:00", "close": "20:00"}
        ]
        for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    }
    cfg["greeting"] = "Hi, thanks for calling Sunrise Cafe. How can I help?"
    cfg["safety"]["recording_notice"] = "This call is recorded."
    c.put(
        f"/api/v1/agents/{agent['id']}/configuration",
        json={"revision": draft["revision"], "config": cfg},
        headers=h,
    ).raise_for_status()
    v = c.post(f"/api/v1/agents/{agent['id']}/versions", json={}, headers=h).json()
    c.post(f"/api/v1/agents/{agent['id']}/versions/{v['id']}/publish", headers=h).raise_for_status()

    for n in c.get("/api/v1/phone-numbers").json()["data"]:
        if n["e164"] == DEMO_NUMBER:
            c.delete(f"/api/v1/phone-numbers/{n['id']}", headers=h).raise_for_status()
    carrier = c.post(
        "/api/v1/carriers",
        json={
            "name": "Local softphone",
            "provider": "softphone",
            "allowed_addresses": LOCAL_ADDRESSES,
        },
        headers=h,
    ).json()
    number = c.post(
        "/api/v1/phone-numbers",
        json={
            "carrier_id": carrier["id"],
            "e164": DEMO_NUMBER,
            "label": "Softphone demo",
            "agent_id": agent["id"],
        },
        headers=h,
    ).json()
    assert number["status"] == "active", number
    print(f"Ready. In MicroSIP dial:  sip:{DEMO_NUMBER}@127.0.0.1")
    print(f"(number {number['id']} -> agent {agent['id']}; calls are recorded)")


if __name__ == "__main__":
    main()
