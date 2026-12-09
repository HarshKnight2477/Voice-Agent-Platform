"""Tries an online service out before the platform depends on it.

Each job gets a small piece of real work: understand a recorded sentence, say one, answer a
caller's question with a tool, tell related passages from unrelated ones. A service is only
switched on after its test passed. The test also finds out how the model has to be asked.
"""

from __future__ import annotations

import asyncio
import re
import time
from array import array
from dataclasses import dataclass, field, replace
from typing import Any

from voice_platform.connections.catalog import VENDORS_BY_ID, Job
from voice_platform.connections.online import OnlineService, ServiceError, read_json
from voice_platform.knowledge.ports import EmbeddingError
from voice_platform.providers.embeddings.factory import build_embedding_provider
from voice_platform.providers.llm.factory import build_llm_provider
from voice_platform.providers.speech.online import SAMPLE_RATE, OnlineSpeech, to_wav
from voice_platform.runtime.llm import (
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMRequestError,
    LLMResponse,
    Message,
    StopReason,
    SystemBlock,
    ToolResult,
    ToolSpec,
)
from voice_platform.shared.config import Settings
from voice_platform.tools.catalog import PLATFORM_TOOLS
from voice_platform.voice.catalog import voices_for

TEST_LIMIT = 75.0  # seconds for one test
SLOW = 3.0  # a caller notices a wait longer than this
SAMPLE_SENTENCE = "Hello! Your table for four is booked for Friday at seven in the evening."
# The least thinking first: every second of it is silence on the phone.
EFFORTS = ("none", "minimal", "low", None)

_WHY = {
    "key_refused": "The service refused the key. Check that it was copied completely, is still "
    "active, and may be used for this.",
    "no_credit": "The service says the account has no credit. Add some on its website.",
    "too_busy": "The service says there are too many requests. Wait a minute and try again.",
}


@dataclass(frozen=True)
class Outcome:
    ok: bool
    message: str
    seconds: float | None = None  # what a caller would wait for
    detail: str = ""  # the service's own words
    options: dict[str, Any] = field(default_factory=dict)  # to save with the choice
    sound: bytes | None = None  # WAV, to listen to


def explain(exc: BaseException | None) -> Outcome:
    if isinstance(exc, ServiceError):
        if exc.trouble:
            return Outcome(False, _WHY[exc.trouble], detail=exc.detail)
        if "Timeout" in exc.detail and exc.detail != "ConnectTimeout":
            return Outcome(False, "The service took too long to answer.")
        if exc.status == 0:
            return Outcome(False, "The service didn't answer. Check its address.")
        if exc.status == 404:
            return Outcome(
                False, "The service doesn't know this model or address.", detail=exc.detail
            )
        return Outcome(
            False, f"The service refused the request (code {exc.status}).", detail=exc.detail
        )
    return Outcome(False, "The service couldn't be used.", detail=str(exc or "")[:300])


async def list_models(service: OnlineService) -> list[str]:
    """Asks the service for its models, which also shows whether the key works. Raises
    ServiceError if not."""
    path = {
        "deepgram": "/v1/projects",
        "sarvam": "/v2/models",
        "anthropic": "/v1/models?limit=100",
    }.get(service.style, "/models")
    async with service.client(10.0) as client:
        try:
            data = read_json(await service.send(client, "GET", path))
        except ServiceError as exc:
            # Not every copy of OpenAI's API has a list; the test of each job will tell.
            if service.vendor == "custom" and exc.status in (404, 405, 501):
                return []
            raise
    rows = data.get("data")
    if service.style == "deepgram" or not isinstance(rows, list):
        return []
    ids = {str(r.get("id", "")).removeprefix("models/") for r in rows if isinstance(r, dict)}
    return sorted(i for i in ids if i)[:500]


async def try_out(service: OnlineService, settings: Settings) -> Outcome:
    run = {"listen": _listen, "speak": _speak, "think": _think, "search": _search}[service.job]
    try:
        async with asyncio.timeout(TEST_LIMIT):
            return await run(service, settings)
    except TimeoutError:
        return Outcome(False, "The service took too long to answer.")
    except (ServiceError, EmbeddingError, LLMError) as exc:
        cause = exc.__cause__
        return explain(cause if isinstance(cause, ServiceError) else exc)


def supports(vendor_id: str, job: Job, model: str) -> bool:
    vendor = VENDORS_BY_ID[vendor_id]
    if job not in vendor.models:
        return False
    return job in vendor.any_model or any(m.id == model for m in vendor.models[job])


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def _took(what: str, seconds: float) -> str:
    slow = " That is slow for a phone call." if seconds > SLOW else ""
    return f"{what} in {seconds:.1f} seconds.{slow}"


async def _listen(service: OnlineService, settings: Settings) -> Outcome:
    from voice_platform.voice.clips import CLIP_DIR, CLIP_TEXT, Clip

    wav = (CLIP_DIR / f"{Clip.LINES_BUSY.value}.wav").read_bytes()
    speech = OnlineSpeech(service, timeout_seconds=20)
    try:
        started = time.perf_counter()
        heard = await speech.transcribe(wav, "en-IN")
        seconds = time.perf_counter() - started
    finally:
        await speech.aclose()
    said = _words(CLIP_TEXT[Clip.LINES_BUSY])
    if len(said & _words(heard)) < 0.6 * len(said):
        return Outcome(False, "It didn't understand a clear test sentence.", detail=heard[:200])
    return Outcome(True, _took("Understood a test sentence", seconds), seconds, f"Heard: {heard}")


async def _speak(service: OnlineService, settings: Settings) -> Outcome:
    voices = voices_for(service)
    if not voices:
        return Outcome(False, "Type the name of at least one voice.")
    speech = OnlineSpeech(service, timeout_seconds=20)
    sounds: list[bytes] = []
    first: float | None = None
    try:
        # Typed-in voice names are all tried; the platform's own lists only once.
        for voice in voices if service.vendor == "custom" else voices[:1]:
            sound = b""
            started = time.perf_counter()
            async for part in speech.speak(SAMPLE_SENTENCE, voice=voice.id, language="en-IN"):
                first = first or time.perf_counter() - started
                sound += part
            sounds.append(sound)
    finally:
        await speech.aclose()
    for voice, sound in zip(voices, sounds, strict=False):
        samples = array("h", sound[: len(sound) // 2 * 2])
        if len(samples) < SAMPLE_RATE or max(abs(x) for x in samples) < 500:
            return Outcome(False, f"No speech came back for the voice {voice.name}.")
        if len(samples) > 20 * SAMPLE_RATE:
            return Outcome(False, "The sound came back in a format the platform can't use.")
    seconds = first or 0.0
    return Outcome(True, _took("Started speaking", seconds), seconds, sound=to_wav(sounds[0]))


async def _think(service: OnlineService, settings: Settings) -> Outcome:
    patient = settings.model_copy(update={"llm_timeout_seconds": 20.0, "llm_max_retries": 0})
    last: LLMRequestError | None = None
    result = Outcome(False, "The model didn't answer.")
    for effort in EFFORTS if service.style != "anthropic" else (None,):
        extra = {"reasoning_effort": effort} if effort else {}
        llm = build_llm_provider(patient, replace(service, options={**service.options, **extra}))
        try:
            result = await _answer_a_caller(llm, extra)
        except LLMRequestError as exc:
            cause = exc.__cause__
            if isinstance(cause, ServiceError) and cause.status not in (400, 422):
                raise
            last = exc  # perhaps it doesn't know this setting: ask in another way
            continue
        finally:
            close = getattr(llm, "aclose", None)
            if close is not None:
                await close()
        if result.ok:
            return result
    if last is not None and not result.detail:
        raise last
    return result


async def _answer_a_caller(llm: LLMProvider, extra: dict[str, Any]) -> Outcome:
    """One question the way a call asks it: with every tool the platform has, so a model that
    can't read one of them is found out here."""
    tools = tuple(ToolSpec(t.name, t.description, t.json_schema()) for t in PLATFORM_TOOLS)
    system = (
        SystemBlock(
            "You answer the phone for a restaurant. Use get_hours for questions about opening "
            "hours; never guess. Answer in one short sentence.",
            cacheable=True,
        ),
    )
    question = Message("user", "Hi, what time do you open on Monday?")

    async def ask(*messages: Message) -> tuple[LLMResponse, float]:
        started = time.perf_counter()
        reply = await llm.complete(LLMRequest(system=system, messages=messages, tools=tools))
        return reply, time.perf_counter() - started

    first, waited = await ask(question)
    call = next((c for c in first.tool_calls if c.name == "get_hours"), None)
    if call is None:
        return Outcome(
            False,
            "The model didn't look up the opening hours when asked for them, so it can't be "
            "trusted with bookings either. Choose another model.",
            detail=first.text[:200] or "No answer.",
        )
    results = tuple(
        ToolResult(c.id, '{"monday": "11:30 to 22:00", "open_now": true}') for c in first.tool_calls
    )
    second, also_waited = await ask(
        question, first.as_message(), Message("user", tool_results=results)
    )
    if second.stop_reason is not StopReason.END or not second.text:
        return Outcome(
            False,
            "The model looked up the opening hours but then gave no complete answer.",
            detail=second.text[:200] or "No answer.",
        )
    thinks = {"thinks": True} if getattr(llm, "thought", False) else {}
    seconds = (waited + also_waited) / 2
    return Outcome(
        True,
        _took("Answered a caller's question", seconds),
        seconds,
        f"Said: {second.text[:200]}",
        {**extra, **thinks},
    )


# Passages, each with a question it answers.
_PASSAGES = (
    ("Parking\nThere is free parking behind the building for 20 cars.", "Where can I park my car?"),
    ("Menu\nOur paneer tikka is vegetarian and costs 280 rupees.", "Do you have vegetarian food?"),
    ("Delivery\nWe deliver within 5 km. Orders over 500 rupees are free.", "Do you deliver home?"),
    (
        "Birthdays\nWe bring a free cake if you book for a birthday.",
        "Is there anything special for a birthday?",
    ),
)
_UNRELATED = (
    "What is the weather like tomorrow?",
    "How do I renew my car insurance?",
    "Can you cut my hair this afternoon?",
    "Who won the cricket match yesterday?",
)


async def _search(service: OnlineService, settings: Settings) -> Outcome:
    embedder = build_embedding_provider(settings, service)
    try:
        started = time.perf_counter()
        questions = await embedder.embed([*(q for _, q in _PASSAGES), *_UNRELATED], "query")
        seconds = time.perf_counter() - started
        passages = await embedder.embed([p for p, _ in _PASSAGES], "document")
    finally:
        close = getattr(embedder, "aclose", None)
        if close is not None:
            await close()

    def alike(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=True))

    n = len(_PASSAGES)
    related = [alike(questions[i], passages[i]) for i in range(n)]
    unrelated = [max(alike(q, p) for p in passages) for q in questions[n:]]
    if min(related) <= max(unrelated):
        return Outcome(
            False,
            "It couldn't tell passages that answer a question from ones that don't. Choose "
            "another model.",
            detail=f"related {min(related):.2f}, unrelated {max(unrelated):.2f}",
        )
    # Between the usual wrong passage and the weakest right one, a little nearer the wrong ones:
    # a passage too many does less harm than one too few. Gives 0.47 for bge-m3, the same as
    # tuning it by hand did.
    usual = sum(unrelated) / len(unrelated)
    threshold = round(usual + 0.4 * (min(related) - usual), 3)
    return Outcome(
        True,
        _took("Found the right passages", seconds),
        seconds,
        f"related {min(related):.2f} and up, unrelated {max(unrelated):.2f} and down",
        {"min_similarity": threshold},
    )
