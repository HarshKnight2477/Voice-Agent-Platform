"""The online speech, AI model and search connections, against recorded answer formats."""

from __future__ import annotations

import io
import json
import math
import struct
import wave
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from voice_platform.connections import checks
from voice_platform.connections.catalog import JOBS, VENDORS, VENDORS_BY_ID, Job
from voice_platform.connections.online import BUSY_WAITS, OnlineService, ServiceError, trouble_in
from voice_platform.knowledge.ports import EmbeddingError
from voice_platform.providers.embeddings.factory import min_similarity
from voice_platform.providers.embeddings.online import OnlineEmbeddingProvider
from voice_platform.providers.llm.openai_compatible import OpenAICompatibleLLMProvider, usage_from
from voice_platform.providers.speech.online import OnlineSpeech, split_wav, to_wav
from voice_platform.runtime.llm import (
    LLMRequest,
    LLMRequestError,
    LLMUnavailableError,
    Message,
    StopReason,
    SystemBlock,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
)
from voice_platform.shared.config import Settings
from voice_platform.usage.costing import PriceBook, UsageLine
from voice_platform.voice.catalog import pick_voice, voices_for

KEY = "sk-very-secret-key-1234"
SETTINGS = Settings.model_construct(
    llm_max_retries=1, llm_timeout_seconds=5.0, embedding_dimensions=1024
)
Handler = Callable[[httpx.Request], httpx.Response]


def service(vendor: str, job: Job = "think", model: str = "m", **options: Any) -> OnlineService:
    v = VENDORS_BY_ID[vendor]
    return OnlineService(
        job, v.id, v.style, model, v.base_url or "https://own.test/v1", SecretStr(KEY), options
    )


def client(svc: OnlineService, handler: Handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=svc.base_url, headers=svc.headers(), transport=httpx.MockTransport(handler)
    )


def wav(seconds: float, rate: int = 8000, quiet_at: float | None = None) -> bytes:
    samples = [
        0 if quiet_at is not None and abs(i / rate - quiet_at) < 0.2 else 8000 * (-1) ** (i // 20)
        for i in range(int(seconds * rate))
    ]
    return to_wav(struct.pack(f"<{len(samples)}h", *samples), rate)


def seconds_of(data: bytes) -> float:
    with wave.open(io.BytesIO(data)) as w:
        return w.getnframes() / w.getframerate()


# ---------------------------------------------------------------- keys and refusals


def test_every_service_in_the_list_is_complete() -> None:
    for v in VENDORS:
        assert set(v.models) <= set(JOBS)
        assert v.base_url.startswith("https://") or v.id == "custom"
        for job, models in v.models.items():
            assert models or job in v.any_model, (v.id, job)
            for m in models:
                assert checks.supports(v.id, job, m.id)
    assert not checks.supports("deepgram", "think", "nova-3")
    assert not checks.supports("deepgram", "listen", "anything")
    assert checks.supports("custom", "speak", "anything")


def test_every_listed_model_has_a_price() -> None:
    from voice_platform.api.platform import PRICED_BY

    book = PriceBook.load()
    now = datetime(2026, 12, 9, tzinfo=UTC)
    missing = [
        (v.id, m.id, kind)
        for v in VENDORS
        for job, models in v.models.items()
        for m in models
        for kind in PRICED_BY[job]
        if not book.knows(kind, v.id, m.id, now)
    ]
    assert missing == []


def test_the_key_stays_out_of_prints_and_errors() -> None:
    svc = service("openai")
    assert KEY not in repr(svc) and KEY not in str(svc)
    err = svc.error(401, f'{{"error": "Incorrect API key provided: {KEY}"}}')
    assert KEY not in str(err) and KEY not in err.detail and err.trouble == "key_refused"


@pytest.mark.parametrize(
    ("status", "body", "trouble"),
    [
        (401, "", "key_refused"),
        (403, "invalid subscription key", "key_refused"),
        (400, "API key not valid. Please pass a valid API key.", "key_refused"),
        (402, "", "no_credit"),
        (429, '{"error":{"code":"insufficient_quota"}}', "no_credit"),
        (400, "Your credit balance is too low", "no_credit"),
        (429, "slow down", "too_busy"),
        (400, "bad request", None),
        (500, "oops", None),
    ],
)
def test_what_a_refusal_means(status: int, body: str, trouble: str | None) -> None:
    assert trouble_in(status, body) == trouble


async def test_trouble_is_reported_and_only_what_helps_is_retried() -> None:
    told: list[tuple[str, str]] = []
    svc = replace(service("sarvam"), report=lambda v, t: told.append((v, t)))
    assert not svc.error(402, "").retryable
    assert not svc.error(429, "insufficient_quota").retryable
    assert svc.error(429, "").retryable
    assert svc.error(503, "").retryable
    assert told == [("sarvam", "no_credit"), ("sarvam", "no_credit"), ("sarvam", "too_busy")]


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """What would have been waited for a busy service."""
    waited: list[float] = []

    async def note(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr("voice_platform.connections.online.pause", note)
    monkeypatch.setattr("voice_platform.providers.speech.online.pause", note)
    return waited


async def test_a_busy_service_is_asked_again_before_the_call_suffers(waits: list[float]) -> None:
    refusals = 2

    def busy(r: httpx.Request) -> httpx.Response:
        nonlocal refusals
        refusals -= 1
        if refusals >= 0:
            return httpx.Response(429, text="too many requests")
        if r.url.path.endswith("/audio/speech"):
            return httpx.Response(200, content=bytes(1000))
        return httpx.Response(200, json={"text": "Are you open?"})

    svc = service("openai", "listen")
    speech = OnlineSpeech(svc, client(svc, busy))
    assert await speech.transcribe(wav(1), "en-IN") == "Are you open?"
    refusals = 2
    sound = [x async for x in speech.speak("Yes.", voice="v", language="en-IN")]
    assert b"".join(sound) == bytes(1000)
    assert waits == [*BUSY_WAITS[:2], *BUSY_WAITS[:2]]

    refusals = 1000  # but not for ever
    with pytest.raises(ServiceError, match="too_busy"):
        await speech.transcribe(wav(1), "en-IN")
    with pytest.raises(ServiceError, match="too_busy"):
        _ = [x async for x in speech.speak("Yes.", voice="v", language="en-IN")]
    assert sum(BUSY_WAITS) < 3


# ---------------------------------------------------------------- listen


async def test_sarvam_listening() -> None:
    svc = service("sarvam", "listen", "saaras:v4")
    seen: list[httpx.Request] = []

    def answer(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(200, json={"transcript": " मुझे table book करनी है "})

    speech = OnlineSpeech(svc, client(svc, answer))
    assert await speech.transcribe(wav(1), "hi-IN") == "मुझे table book करनी है"
    assert await speech.transcribe(wav(1), "en-US")
    first, second = seen[0].content, seen[1].content
    assert seen[0].url.path == "/speech-to-text"
    assert seen[0].headers["api-subscription-key"] == KEY
    assert b"codemix" in first and b"hi-IN" in first and b"saaras:v4" in first
    assert b"transcribe" in second and b"en-IN" in second


async def test_long_speech_is_cut_where_it_is_quiet() -> None:
    recording = wav(40, quiet_at=24.0)
    pieces = split_wav(recording)
    assert [round(seconds_of(p)) for p in pieces] == [24, 16]
    assert math.isclose(sum(seconds_of(p) for p in pieces), 40, abs_tol=0.01)
    assert split_wav(wav(5)) and len(split_wav(wav(5))) == 1

    svc = service("sarvam", "listen")
    words = iter(["first part", "second part"])
    speech = OnlineSpeech(
        svc, client(svc, lambda r: httpx.Response(200, json={"transcript": next(words)}))
    )
    assert await speech.transcribe(recording, "en-IN") == "first part second part"


async def test_deepgram_listening() -> None:
    svc = service("deepgram", "listen", "nova-3")
    seen: list[httpx.Request] = []

    def answer(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        alternatives = [{"transcript": "A table for two."}]
        return httpx.Response(200, json={"results": {"channels": [{"alternatives": alternatives}]}})

    speech = OnlineSpeech(svc, client(svc, answer))
    assert await speech.transcribe(wav(1), "en-IN") == "A table for two."
    await speech.transcribe(wav(1), "hi-IN")
    assert seen[0].headers["authorization"] == f"Token {KEY}"
    assert seen[0].content.startswith(b"RIFF")
    asked = [dict(r.url.params) for r in seen]
    assert asked[0]["language"] == "en-IN" and asked[1]["language"] == "multi"
    assert all(a["mip_opt_out"] == "true" for a in asked)  # no training on callers' voices
    empty = OnlineSpeech(svc, client(svc, lambda r: httpx.Response(200, json={"results": {}})))
    with pytest.raises(ServiceError):
        await empty.transcribe(wav(1), "en-IN")


async def test_openai_style_listening() -> None:
    seen: list[httpx.Request] = []

    def answer(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(200, json={"text": "hello"})

    for vendor in ("openai", "groq"):
        svc = service(vendor, "listen")
        assert await OnlineSpeech(svc, client(svc, answer)).transcribe(wav(1), "hi-IN") == "hello"
    assert b'name="languages[]"' in seen[0].content and b'name="language"' not in seen[0].content
    assert b'name="language"' in seen[1].content
    assert str(seen[1].url) == "https://api.groq.com/openai/v1/audio/transcriptions"


# ---------------------------------------------------------------- speak


async def _spoken(svc: OnlineService, handler: Handler, **kw: Any) -> bytes:
    speech = OnlineSpeech(svc, client(svc, handler))
    args = {"voice": "v", "language": "en-IN", **kw}
    return b"".join([part async for part in speech.speak("Namaste", **args)])


async def test_speaking_requests_and_sound() -> None:
    seen: list[httpx.Request] = []
    pcm = b"\x01\x02" * 4000

    def answer(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(200, content=pcm)

    assert await _spoken(service("sarvam", "speak", "bulbul:v4-flash"), answer, rate=1.1) == pcm
    body = json.loads(seen[0].content)
    assert seen[0].url.path == "/text-to-speech/stream"
    assert (body["speaker"], body["pace"], body["output_audio_codec"]) == ("v", 1.1, "linear16")
    assert body["speech_sample_rate"] == 24000 and body["language_code"] == "en-IN"

    deepgram = service("deepgram", "speak", "flux")
    assert await _spoken(deepgram, answer, voice="flux-priya-en", rate=1.12) == pcm
    await _spoken(deepgram, answer, voice="flux-anjali-hi", rate=1.12)
    assert dict(seen[1].url.params)["model"] == "flux-priya-en"
    assert dict(seen[1].url.params)["speed"] == "1.10"
    assert "speed" not in seen[2].url.params

    await _spoken(service("custom", "speak", "kokoro"), answer)
    assert json.loads(seen[3].content)["response_format"] == "pcm"


async def test_a_wav_header_is_not_played() -> None:
    pcm = b"\x01\x02" * 4000
    svc = service("custom", "speak")
    assert await _spoken(svc, lambda r: httpx.Response(200, content=to_wav(pcm))) == pcm


async def test_no_sound_or_a_refusal_is_an_error() -> None:
    svc = service("sarvam", "speak")
    with pytest.raises(ServiceError, match="502"):
        await _spoken(svc, lambda r: httpx.Response(200, content=b""))
    with pytest.raises(ServiceError) as refused:
        await _spoken(svc, lambda r: httpx.Response(402, text="pay up"))
    assert refused.value.trouble == "no_credit"


def test_an_agent_gets_the_nearest_voice_after_a_switch() -> None:
    sarvam = voices_for(service("sarvam", "speak"))
    assert pick_voice(sarvam, "am_michael", "en-IN") == "dev_en_conversational"
    assert pick_voice(sarvam, "af_heart", "en-US") == "simran_en_customer"
    assert (
        "hi" in next(v for v in sarvam if v.id == pick_voice(sarvam, "hm_psi", "hi-IN")).languages
    )
    assert pick_voice(sarvam, "neha_en_customer", "en-IN") == "neha_en_customer"
    local = voices_for(None)
    assert pick_voice(local, "flux-rohan-en", "en-IN") == "am_michael"
    own = voices_for(service("custom", "speak", voices=["alloy", "nova"]))
    assert pick_voice(own, "af_heart", "en-IN") == "alloy"
    ids = [v.id for vendor in ("sarvam", "deepgram") for v in voices_for(service(vendor))]
    assert len(ids) == len(set(ids))


# ---------------------------------------------------------------- think


def _chat(message: dict[str, Any], finish: str = "stop", **usage: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "m-1",
            "choices": [{"message": message, "finish_reason": finish}],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    )


_TOOL = ToolSpec("get_hours", "Opening hours", {"type": "object", "properties": {}})
_SIGNED_CALL = {
    "id": "c1",
    "type": "function",
    "function": {"name": "get_hours", "arguments": '{"day": "monday"}'},
    "extra_content": {"google": {"thought_signature": "abc"}},
}


def _request(*messages: Message) -> LLMRequest:
    return LLMRequest((SystemBlock("Be kind."),), messages, tools=(_TOOL,))


async def test_a_tool_call_and_its_result_go_back_as_they_came() -> None:
    svc = service("gemini", model="gemini-3.5-flash-lite", reasoning_effort="minimal")
    bodies: list[dict[str, Any]] = []
    answers = iter(
        [
            _chat({"role": "assistant", "content": None, "tool_calls": [_SIGNED_CALL]}),
            _chat({"role": "assistant", "content": "<think>hm</think>We open at nine."}),
        ]
    )

    def answer(r: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(r.content))
        return next(answers)

    llm = OpenAICompatibleLLMProvider(svc, SETTINGS, client(svc, answer))
    question = Message("user", "When do you open?")
    first = await llm.complete(_request(question))
    assert first.stop_reason is StopReason.TOOL_USE
    assert first.tool_calls == (ToolCall("c1", "get_hours", {"day": "monday"}),)
    second = await llm.complete(
        _request(
            question, first.as_message(), Message("user", tool_results=(ToolResult("c1", "9"),))
        )
    )
    assert second.text == "We open at nine."
    assert bodies[0]["reasoning_effort"] == "minimal" and bodies[0]["max_tokens"] == 1200
    assert [m["role"] for m in bodies[1]["messages"]] == ["system", "user", "assistant", "tool"]
    assert bodies[1]["messages"][2]["tool_calls"] == [_SIGNED_CALL]


async def test_another_models_reply_is_rebuilt_not_replayed() -> None:
    svc = service("openai", model="gpt-6-luna", reasoning_effort="none")
    body: dict[str, Any] = {}

    def answer(r: httpx.Request) -> httpx.Response:
        body.update(json.loads(r.content))
        return _chat({"content": "ok"})

    llm = OpenAICompatibleLLMProvider(svc, SETTINGS, client(svc, answer))
    for foreign in ([{"type": "text"}], {"from": "groq:other", "message": {"content": "x"}}):
        turn = Message("assistant", "", (ToolCall("c9", "get_hours", {}),), (), foreign)
        await llm.complete(_request(Message("user", "hi"), turn))
        sent = body["messages"][2]
        assert sent["tool_calls"][0]["function"] == {"name": "get_hours", "arguments": "{}"}
    assert body["max_completion_tokens"] == 400 and "max_tokens" not in body


async def test_model_failures() -> None:
    svc = service("groq")
    count = 0

    def answer(status: int, text: str = "") -> Handler:
        def handle(r: httpx.Request) -> httpx.Response:
            nonlocal count
            count += 1
            return httpx.Response(status, text=text)

        return handle

    async def tries(handler: Handler, error: type[Exception]) -> int:
        nonlocal count
        count = 0
        with pytest.raises(error):
            await OpenAICompatibleLLMProvider(svc, SETTINGS, client(svc, handler)).complete(
                _request(Message("user", "hi"))
            )
        return count

    assert await tries(answer(429), LLMUnavailableError) == 1 + len(BUSY_WAITS)
    assert await tries(answer(503), LLMUnavailableError) == 2  # once more, quickly
    assert await tries(answer(503), LLMUnavailableError) == 2
    assert await tries(answer(402), LLMRequestError) == 1
    assert await tries(answer(401), LLMRequestError) == 1
    assert await tries(answer(200, "<html>"), LLMUnavailableError) == 2
    assert await tries(answer(200, '{"choices": []}'), LLMUnavailableError) == 1


def test_tokens_are_counted_as_they_are_billed() -> None:
    assert usage_from(
        {
            "prompt_tokens": 3000,
            "completion_tokens": 50,
            "total_tokens": 3250,  # 200 tokens of thinking only show up here
            "prompt_tokens_details": {"cached_tokens": 2000, "cache_write_tokens": 500},
        }
    ) == Usage(500, 250, 2000, 500)
    assert usage_from({}) == Usage()


# ---------------------------------------------------------------- search


async def test_search_vectors_fit_the_database() -> None:
    svc = service("sarvam", "search", "embeddinggemma-2")
    sent: list[dict[str, Any]] = []

    def answer(r: httpx.Request) -> httpx.Response:
        body = json.loads(r.content)
        sent.append(body)
        rows = [{"index": i, "embedding": [float(i + 1)] * 768} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": rows[::-1]})

    embedder = OnlineEmbeddingProvider(svc, 1024, client(svc, answer))
    vectors = await embedder.embed(["a"] * 40, "document")
    assert len(sent) == 2 and len(vectors) == 40 and {len(v) for v in vectors} == {1024}
    assert math.isclose(sum(x * x for x in vectors[3]), 1.0, rel_tol=1e-6)
    await embedder.embed(["where?"], "query")
    assert sent[0]["input"][0] == "title: none | text: a"
    assert sent[2]["input"] == ["task: search result | query: where?"]
    assert embedder.model_id == "sarvam:embeddinggemma-2"


async def test_search_models_that_do_not_fit_are_refused() -> None:
    svc = service("custom", "search")

    def big(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * 3072}]})

    with pytest.raises(EmbeddingError, match="at most 1024"):
        await OnlineEmbeddingProvider(svc, 1024, client(svc, big)).embed(["a"], "query")


def test_how_similar_is_enough() -> None:
    own = Settings.model_construct(embedding_provider="ollama", knowledge_min_similarity=None)
    assert min_similarity(own) == 0.47
    assert min_similarity(own, service("openai", "search", min_similarity=0.3)) == 0.3
    fixed = own.model_copy(update={"knowledge_min_similarity": 0.6})
    assert min_similarity(fixed, service("openai", "search", min_similarity=0.3)) == 0.6


# ---------------------------------------------------------------- prices


def test_typed_prices_are_used_and_win() -> None:
    at = datetime(2026, 12, 9, tzinfo=UTC)
    book = PriceBook.load()
    tokens = UsageLine("llm_input_tokens", "custom", "my-model", Decimal(2_000_000))
    assert not book.price([tokens], at).complete
    typed = book.with_prices([("custom", "my-model", {"llm_input_tokens": 0.5})])
    assert typed.price([tokens], at).total_usd == Decimal("1.0")
    known = UsageLine("tts_characters", "deepgram", "flux", Decimal(1000))
    cheaper = book.with_prices([("deepgram", "flux", {"tts_characters": 0.01})])
    assert cheaper.price([known], at).total_usd == Decimal("0.01")
    assert book.price([known], at).total_usd == Decimal("0.045")
