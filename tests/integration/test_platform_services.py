"""The operator connects online services by hand: save a key, try it, switch to it."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from api_harness import Harness, csrf, make_harness, signup, unique_email
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.connections.live import LiveEmbedder, LiveLLM, LiveRetriever
from voice_platform.connections.models import ServiceConnection
from voice_platform.connections.online import OnlineService
from voice_platform.connections.service import LiveServices, TroubleLog, recent_troubles
from voice_platform.knowledge.models import KnowledgeJob
from voice_platform.runtime.llm import LLMRequest, LLMRequestError, Message
from voice_platform.shared.config import Settings

pytestmark = pytest.mark.integration

GOOD_KEY = "good-key-abcd1234"
SPEECH = (b"\x00\x10" * 20 + b"\x00\xf0" * 20) * 1200  # two seconds of a loud hum
WORDS = "Sorry, all our lines are busy right now. Please call back in a few minutes. Goodbye."


class FakeVendor:
    """Behaves like a service that copies OpenAI's API."""

    def __init__(self) -> None:
        self.status = 200
        self.efforts: set[str | None] = {"low", None}  # can't turn its thinking off
        self.asked: list[str] = []

    def __call__(self, r: httpx.Request) -> httpx.Response:
        path = r.url.path.rpartition("/v1")[2]
        self.asked.append(path)
        if r.headers.get("authorization") != f"Bearer {GOOD_KEY}":
            return httpx.Response(401, json={"error": f"bad key {r.headers.get('authorization')}"})
        if self.status != 200:
            return httpx.Response(self.status, text="no")
        if path == "/models":
            return httpx.Response(200, json={"data": [{"id": "models/big"}, {"id": "small"}]})
        if path == "/audio/transcriptions":
            return httpx.Response(200, json={"text": WORDS})
        if path == "/audio/speech":
            return httpx.Response(200, content=SPEECH)
        body = json.loads(r.content)
        if path == "/embeddings":
            rows = [{"index": i, "embedding": _vector(t)} for i, t in enumerate(body["input"])]
            return httpx.Response(200, json={"data": rows})
        assert path == "/chat/completions"
        if body.get("reasoning_effort") not in self.efforts:
            return httpx.Response(400, text="unsupported reasoning_effort")
        message: dict[str, Any] = {"content": f"We open at half past eleven. ({body['model']})"}
        if body.get("tools") and body["messages"][-1]["role"] == "user" and body["model"] != "dumb":
            function = {"name": "get_hours", "arguments": "{}"}
            message = {"content": None, "tool_calls": [{"id": "c1", "function": function}]}
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": {}})


def _vector(t: str) -> list[float]:
    topics = (("park",), ("vegetarian",), ("deliver",), ("birthday",))
    return [1.0 if any(w in t.lower() for w in ws) else 0.05 for ws in topics] + [0.3]


@pytest.fixture
def vendor(monkeypatch: pytest.MonkeyPatch) -> FakeVendor:
    fake = FakeVendor()

    def client(self: OnlineService, timeout_seconds: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url, headers=self.headers(), transport=httpx.MockTransport(fake)
        )

    monkeypatch.setattr(OnlineService, "client", client)
    return fake


async def _forget_all(sm: async_sessionmaker[AsyncSession]) -> None:
    async with sm() as s, s.begin():
        await s.execute(text("DELETE FROM service_choices"))
        await s.execute(text("DELETE FROM service_connections"))


@pytest.fixture
async def op(
    app_sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[Harness, dict[str, str]]]:
    await _forget_all(app_sessions)
    boss = unique_email()
    gen = make_harness(
        app_sessions,
        operator_email=boss,
        speech_provider="none",
        llm_provider="none",
        embedding_provider="none",
    )
    h = await gen.__anext__()
    headers = csrf(await signup(h, boss))
    token = h.mailer.last_token("verify_email")
    await h.client.post("/api/v1/auth/verify-email", json={"token": token}, headers=headers)
    yield h, headers
    await gen.aclose()
    await _forget_all(app_sessions)


URL = "/api/v1/platform"
CUSTOM = {"api_key": GOOD_KEY, "base_url": "https://own.test/v1/"}
PRICES = {"llm_input_tokens": "0.5", "llm_output_tokens": "1"}


async def test_a_key_is_checked_saved_encrypted_and_never_shown(
    op: tuple[Harness, dict[str, str]], vendor: FakeVendor
) -> None:
    h, headers = op
    put = h.client.put
    wrong = await put(f"{URL}/connections/openai", json={"api_key": "bad-key"}, headers=headers)
    assert wrong.status_code == 422 and "bad-key" not in wrong.text
    for key in ("", "two words", "line\nbreak", "naïve"):
        bad = await put(f"{URL}/connections/openai", json={"api_key": key}, headers=headers)
        assert bad.status_code == 422, key
    saved = await put(
        f"{URL}/connections/openai", json={"api_key": f" {GOOD_KEY}\n"}, headers=headers
    )
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"key_hint": "1234", "models": ["big", "small"]}
    overview = await h.client.get(f"{URL}/services")
    assert GOOD_KEY not in overview.text + saved.text
    async with h.sessions() as s:
        row = await s.get(ServiceConnection, "openai")
        assert row is not None and GOOD_KEY not in row.api_key_encrypted
    events = (await h.client.get(f"{URL}/events")).text
    assert "connection.saved" in events and GOOD_KEY not in events
    assert (await put(f"{URL}/connections/nobody", json=CUSTOM, headers=headers)).status_code == 404


@pytest.mark.parametrize(
    "address", ["", "own.test/v1", "ftp://own.test", "https://u:p@own.test", "https://x.test/?a=b"]
)
async def test_odd_addresses_are_refused(
    op: tuple[Harness, dict[str, str]], vendor: FakeVendor, address: str
) -> None:
    h, headers = op
    body = {"api_key": GOOD_KEY, "base_url": address}
    resp = await h.client.put(f"{URL}/connections/custom", json=body, headers=headers)
    assert resp.status_code == 422 and resp.json()["code"] == "invalid_address"
    assert vendor.asked == []


async def test_connecting_everything_makes_calls_possible(
    op: tuple[Harness, dict[str, str]], vendor: FakeVendor
) -> None:
    h, headers = op
    agent = await h.client.post(
        "/api/v1/agents",
        json={"name": "Desk", "template_key": "restaurant_receptionist"},
        headers=headers,
    )
    test_call = f"/api/v1/agents/{agent.json()['id']}/test-calls"
    early = await h.client.post(test_call, json={}, headers=headers)
    assert early.status_code == 503 and early.json()["code"] == "not_set_up"
    assert (await h.client.get("/api/v1/voices")).json()[0]["id"] == "af_heart"

    async def switch(job: str, **body: Any) -> httpx.Response:
        body = {"vendor": "custom", "model": "m", **body}
        return await h.client.put(f"{URL}/services/{job}", json=body, headers=headers)

    assert (await switch("think", prices=PRICES)).json()["code"] == "not_connected"
    saved = await h.client.put(f"{URL}/connections/custom", json=CUSTOM, headers=headers)
    assert saved.status_code == 200, saved.text
    assert (await switch("think")).json()["code"] == "price_missing"

    tried = await h.client.post(
        f"{URL}/services/think/test", json={"vendor": "custom", "model": "m"}, headers=headers
    )
    assert tried.json()["ok"] and not tried.json()["switched"]
    dumb = (await switch("think", model="dumb", prices=PRICES)).json()
    assert not dumb["ok"] and not dumb["switched"] and "opening hours" in dumb["message"]

    for job, body in {
        "listen": {"prices": {"stt_minutes": 0}},
        "speak": {"voices": ["alloy", "nova"], "prices": {"tts_characters": "0.01"}},
        "think": {"prices": PRICES},
        "search": {},
    }.items():
        done = await switch(job, **body)
        assert done.status_code == 200, (job, done.text)
        assert done.json()["switched"], (job, done.text)
        assert bool(done.json()["sound"]) == (job == "speak")

    overview = (await h.client.get(f"{URL}/services")).json()
    assert overview["can_call"] and all(j["ready"] for j in overview["jobs"])
    assert [v["id"] for v in (await h.client.get("/api/v1/voices")).json()] == ["alloy", "nova"]
    sample = await h.client.post("/api/v1/voices/nova/preview", json={}, headers=headers)
    assert sample.status_code == 200 and sample.content.startswith(b"RIFF")
    assert (await h.client.post(test_call, json={}, headers=headers)).status_code != 503

    services = await h.client._transport.app.state.services.current()  # type: ignore[attr-defined]
    assert services.think.options["reasoning_effort"] == "low"  # found by the test
    assert services.think.options["prices"]["llm_cached_tokens"] == 0.5
    assert 0.1 < services.search.options["min_similarity"] < 1

    in_use = await h.client.delete(f"{URL}/connections/custom", headers=headers)
    assert in_use.status_code == 409
    for job in ("listen", "speak", "think", "search"):
        back = await h.client.delete(f"{URL}/services/{job}", headers=headers)
        assert back.status_code == 204
    gone = await h.client.delete(f"{URL}/connections/custom", headers=headers)
    assert gone.status_code == 204
    assert not (await h.client.get(f"{URL}/services")).json()["can_call"]


async def test_changing_the_search_model_reads_every_document_again(
    op: tuple[Harness, dict[str, str]], vendor: FakeVendor
) -> None:
    h, headers = op
    doc, waiting = uuid.uuid4(), uuid.uuid4()
    async with h.sessions() as s, s.begin():
        for d, status in ((doc, "done"), (doc, "done"), (waiting, "queued")):
            s.add(KnowledgeJob(organization_id=uuid.uuid4(), document_id=d, status=status))
    await h.client.put(f"{URL}/connections/custom", json=CUSTOM, headers=headers)
    body = {"vendor": "custom", "model": "m"}

    async def queued() -> tuple[int, int]:
        async with h.sessions() as s:
            rows = list(
                await s.scalars(
                    select(KnowledgeJob.document_id).where(KnowledgeJob.status == "queued")
                )
            )
        return rows.count(doc), rows.count(waiting)

    for _ in range(2):  # the same model again: nothing to do
        done = await h.client.put(f"{URL}/services/search", json=body, headers=headers)
        assert done.json()["switched"]
    assert (await queued())[1] == 1
    async with h.sessions() as s, s.begin():
        await s.execute(
            text("UPDATE knowledge_jobs SET status = 'done' WHERE document_id IN (:a, :b)"),
            {"a": doc, "b": waiting},
        )
    await h.client.put(f"{URL}/services/search", json=body, headers=headers)
    assert await queued() == (0, 0)


async def test_running_processes_follow_a_switch(
    op: tuple[Harness, dict[str, str]], vendor: FakeVendor
) -> None:
    h, headers = op
    app: Any = h.client._transport.app  # type: ignore[attr-defined]
    live: LiveServices = app.state.services
    settings: Settings = live._settings
    llm, embedder = LiveLLM(live, settings), LiveEmbedder(live, settings)
    ask = LLMRequest((), (Message("user", "hello"),))
    with pytest.raises(LLMRequestError):
        await llm.complete(ask)
    assert (await embedder()).model_id == "none"

    await h.client.put(f"{URL}/connections/custom", json=CUSTOM, headers=headers)
    for model in ("one", "two"):
        body = {"vendor": "custom", "model": model, "prices": PRICES}
        await h.client.put(f"{URL}/services/think", json=body, headers=headers)
        assert (await llm.complete(ask)).text.endswith(f"({model})")
    await h.client.put(
        f"{URL}/services/search", json={"vendor": "custom", "model": "e"}, headers=headers
    )
    assert (await embedder()).model_id == "custom:e"
    found = await LiveRetriever(h.sessions, live, settings).search(
        uuid.uuid4(), [uuid.uuid4()], "Where can I park?"
    )
    assert found.hits == [] and found.min_similarity > 0


async def test_trouble_reaches_the_operator(
    op: tuple[Harness, dict[str, str]], vendor: FakeVendor
) -> None:
    h, headers = op
    app: Any = h.client._transport.app  # type: ignore[attr-defined]
    await h.client.put(f"{URL}/connections/custom", json=CUSTOM, headers=headers)
    body = {"vendor": "custom", "model": "m", "prices": PRICES}
    await h.client.put(f"{URL}/services/think", json=body, headers=headers)
    llm = LiveLLM(app.state.services, app.state.services._settings)
    vendor.status = 402
    with pytest.raises(LLMRequestError):
        await llm.complete(LLMRequest((), (Message("user", "hello"),)))
    await app.state.services._report.flush()
    assert await recent_troubles(h.sessions) == ["service_no_credit"]
    shown = {
        v["id"]: v["connection"] for v in (await h.client.get(f"{URL}/services")).json()["vendors"]
    }
    assert shown["custom"]["trouble"] == "no_credit"

    vendor.status = 200  # paid: switching again clears it
    await h.client.put(f"{URL}/services/think", json=body, headers=headers)
    assert await recent_troubles(h.sessions) == []


async def test_a_flood_of_trouble_is_written_once(
    app_sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    log, saved = TroubleLog(app_sessions), []

    async def save(vendor: str, trouble: str) -> None:
        saved.append((vendor, trouble))

    monkeypatch.setattr(log, "_save", save)
    for _ in range(50):
        log("groq", "too_busy")
    log("groq", "no_credit")
    await asyncio.sleep(0)
    await log.flush()
    assert saved == [("groq", "too_busy"), ("groq", "no_credit")]
