"""Load the models that run on this computer before the first call, and keep them loaded.

Run:  uv run python -m voice_platform.voice.keep_ready [FILE]     (go_online.py does)

A local model that isn't in memory can take a minute to load, longer than a caller waits, and
Ollama puts it away after half an hour without calls (OLLAMA_KEEP_ALIVE). While it loads, the
computer is also too busy to notice a caller who interrupts. FILE is created once everything
is ready. Jobs done by a connected online service are skipped.
"""

from __future__ import annotations

import asyncio
import io
import sys
import time
import wave
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from voice_platform.connections.service import Services, load_services
from voice_platform.infrastructure import models_registry  # noqa: F401  (all tables known to the ORM)
from voice_platform.infrastructure.database import create_engine, create_sessionmaker
from voice_platform.providers.embeddings.factory import build_embedding_provider
from voice_platform.providers.llm.ollama_provider import OllamaLLMProvider
from voice_platform.shared.config import Settings, get_settings
from voice_platform.shared.logging import configure_logging, get_logger

log = get_logger(__name__)
EVERY = 600.0  # seconds; well under OLLAMA_KEEP_ALIVE


def _silence(seconds: float = 0.5, rate: int = 16000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(2 * int(seconds * rate)))
    return out.getvalue()


def jobs(settings: Settings, services: Services) -> dict[str, Callable[[], Awaitable[None]]]:
    """What has to be loaded on this computer, by name."""

    async def think() -> None:
        provider = OllamaLLMProvider(settings)
        try:
            await provider.warm_up()
        finally:
            await provider.aclose()

    async def search() -> None:
        await build_embedding_provider(settings).embed(["opening hours"], "query")

    async def listen() -> None:
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post(
                f"{settings.local_stt_url}/audio/transcriptions",
                files={"file": ("a.wav", _silence(), "audio/wav")},
                data={"model": settings.local_stt_model, "language": "en"},
            )
            r.raise_for_status()

    async def speak() -> None:
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post(
                f"{settings.local_tts_url}/audio/speech",
                json={"model": "kokoro", "voice": settings.local_tts_voice, "input": "Hello."},
            )
            r.raise_for_status()

    found: dict[str, Callable[[], Awaitable[None]]] = {}
    if services.think is None and settings.llm_provider == "ollama":
        found["think"] = think
    if services.search is None and settings.embedding_provider == "ollama":
        found["search"] = search
    if settings.speech_provider == "local":
        if services.listen is None:
            found["listen"] = listen
        if services.speak is None:
            found["speak"] = speak
    return found


async def load(settings: Settings, services: Services) -> bool:
    """One after the other: together they would fight over the same memory and disk."""
    fine = True
    for name, job in jobs(settings, services).items():
        started = time.perf_counter()
        try:
            await job()
        except Exception as exc:  # a call still works, only slower; tried again next time
            fine = False
            log.warning("keep_ready.failed", job=name, error=type(exc).__name__)
        else:
            log.info("keep_ready.loaded", job=name, seconds=round(time.perf_counter() - started, 1))
    return fine


async def main(ready: Path | None = None) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    engine = create_engine(settings, pool_size=1, max_overflow=1)
    sessions = create_sessionmaker(engine)
    while True:
        try:
            fine = await load(settings, await load_services(sessions, settings))
        except Exception as exc:  # the database is away for a moment
            fine = False
            log.warning("keep_ready.no_settings", error=type(exc).__name__)
        if fine and ready is not None:
            ready.touch()  # noqa: ASYNC240  (instant)
        await asyncio.sleep(EVERY if fine else 30)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]) if len(sys.argv) > 1 else None))
