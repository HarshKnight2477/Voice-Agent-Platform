"""Speech-to-text and text-to-speech from online services, over plain HTTPS.

Whole sentences in both directions: the platform decides when a caller has finished
(voice/listening.py), so it sends each finished piece of speech and gets its words back. That
keeps the turn-taking tuned in phase 8.5 the same whatever service is used.

API formats checked in the services' own documentation on 2026-12-08.
"""

from __future__ import annotations

import io
import wave
from array import array
from collections.abc import AsyncIterator

import httpx

from voice_platform.connections.online import (
    BUSY_WAITS,
    OnlineService,
    ServiceError,
    pause,
    read_json,
)

SAMPLE_RATE = 24_000  # of the speech that comes back: 16-bit, one channel
# Sarvam takes up to 30 seconds of audio at a time.
PIECE_SECONDS = 28
LOOK_BACK_SECONDS = 8  # cut at the quietest moment in the last part of a piece
_SARVAM_LANGUAGES = {"en", "hi", "bn", "gu", "kn", "ml", "mr", "od", "pa", "ta", "te"}


def _base(language: str) -> str:
    return language.split("-")[0].lower()


def sarvam_language(language: str) -> str:
    base = {"or": "od"}.get(_base(language), _base(language))
    return f"{base}-IN" if base in _SARVAM_LANGUAGES else "en-IN"


def deepgram_language(language: str) -> str:
    # "multi" follows callers who mix Hindi and English.
    base = _base(language)
    return "multi" if base == "hi" else language if base == "en" else base


def split_wav(wav: bytes, piece_seconds: int = PIECE_SECONDS) -> list[bytes]:
    """The recording in pieces of at most piece_seconds, cut where it is quietest."""
    with wave.open(io.BytesIO(wav), "rb") as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        if w.getnframes() <= piece_seconds * rate or width != 2:
            return [wav]
        samples = array("h", w.readframes(w.getnframes()))
    window = rate * channels // 10  # 100 ms
    longest = piece_seconds * rate * channels
    pieces: list[bytes] = []
    start = 0
    while start < len(samples):
        end = min(start + longest, len(samples))
        if end < len(samples):
            first = end - LOOK_BACK_SECONDS * rate * channels
            end = min(
                range(first, end - window + 1, window),
                key=lambda at: sum(abs(s) for s in samples[at : at + window : 8]),
            )
            end += (window // 2) // channels * channels
        pieces.append(to_wav(samples[start:end].tobytes(), rate, channels))
        start = end
    return pieces


def to_wav(pcm: bytes, rate: int = SAMPLE_RATE, channels: int = 1) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


class OnlineSpeech:
    """`service.job` says which of the two methods makes sense."""

    def __init__(
        self,
        service: OnlineService,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self.service = service
        self._client = client or service.client(timeout_seconds)

    async def aclose(self) -> None:
        await self._client.aclose()

    # --- listen ---------------------------------------------------------------------------

    async def transcribe(self, wav: bytes, language: str) -> str:
        style = self.service.style
        if style == "deepgram":
            return await self._deepgram_words(wav, language)
        if style == "sarvam":
            words = [await self._sarvam_words(piece, language) for piece in split_wav(wav)]
            return " ".join(w for w in words if w)
        return await self._openai_words(wav, language)

    async def _sarvam_words(self, wav: bytes, language: str) -> str:
        r = await self.service.send(
            self._client,
            "POST",
            "/speech-to-text",
            files={"file": ("speech.wav", wav, "audio/wav")},
            data={
                "model": self.service.model,
                # codemix: Hindi in its own script with the English words left in English.
                "mode": "transcribe" if _base(language) == "en" else "codemix",
                "language_code": sarvam_language(language),
            },
        )
        return str(read_json(r).get("transcript") or "").strip()

    async def _deepgram_words(self, wav: bytes, language: str) -> str:
        r = await self.service.send(
            self._client,
            "POST",
            "/v1/listen",
            params={
                "model": self.service.model,
                "language": deepgram_language(language),
                "smart_format": "true",
                "mip_opt_out": "true",  # callers' voices are not to be kept for training
            },
            content=wav,
            headers={"Content-Type": "audio/wav"},
        )
        data = read_json(r)
        try:
            return str(data["results"]["channels"][0]["alternatives"][0]["transcript"]).strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise ServiceError(502, None, "unexpected answer") from exc

    async def _openai_words(self, wav: bytes, language: str) -> str:
        # OpenAI's newer models take a list of likely languages; everything else takes one.
        newer = self.service.vendor == "openai"
        hint: dict[str, str | list[str]] = (
            {"languages[]": sorted({_base(language), "en"})}
            if newer
            else {"language": _base(language)}
        )
        r = await self.service.send(
            self._client,
            "POST",
            "/audio/transcriptions",
            files={"file": ("speech.wav", wav, "audio/wav")},
            data={"model": self.service.model, "response_format": "json", **hint},
        )
        return str(read_json(r).get("text") or "").strip()

    # --- speak ----------------------------------------------------------------------------

    async def speak(
        self, text: str, *, voice: str, language: str, rate: float = 1.0
    ) -> AsyncIterator[bytes]:
        """Sound as it is made: 16-bit, one channel, SAMPLE_RATE. Asked again while the service
        is too busy, which it says before any sound comes."""
        request = self._speak_request(text, voice, language, rate)
        for wait in (*BUSY_WAITS, None):
            try:
                async for sound in self._sound(*request):
                    yield sound
                return
            except ServiceError as exc:
                if wait is None or exc.trouble != "too_busy":
                    raise
            await pause(wait)

    async def _sound(
        self, path: str, params: dict[str, str], body: dict[str, object]
    ) -> AsyncIterator[bytes]:
        head = b""
        started = False
        try:
            async with self._client.stream("POST", path, params=params, json=body) as r:
                if r.status_code != 200:
                    await r.aread()
                    raise self.service.error(r.status_code, r.text)
                async for chunk in r.aiter_bytes():
                    if started:
                        yield chunk
                        continue
                    head += chunk
                    if len(head) < 44:
                        continue
                    started = True
                    # Raw sound was asked for; some services put a WAV header on it anyway.
                    sound = head[44:] if head.startswith(b"RIFF") else head
                    if sound:
                        yield sound
        except httpx.HTTPError as exc:
            raise ServiceError(0, None, type(exc).__name__) from exc
        if not started:
            raise ServiceError(502, None, "no sound came back")

    def _speak_request(
        self, text: str, voice: str, language: str, rate: float
    ) -> tuple[str, dict[str, str], dict[str, object]]:
        if self.service.style == "sarvam":
            return (
                "/text-to-speech/stream",
                {},
                {
                    "text": text,
                    "language_code": sarvam_language(language),
                    "speaker": voice,
                    "model": self.service.model,
                    "pace": rate,
                    "speech_sample_rate": SAMPLE_RATE,
                    "output_audio_codec": "linear16",
                },
            )
        if self.service.style == "deepgram":
            params = {
                "model": voice,  # the voice's name includes the model: flux-priya-en
                "encoding": "linear16",
                "sample_rate": str(SAMPLE_RATE),
                "mip_opt_out": "true",
            }
            if voice.endswith("-en") and rate != 1.0:  # only English voices can change speed
                params["speed"] = f"{round(rate * 20) / 20:.2f}"
            return "/v2/speak", params, {"text": text}
        return (
            "/audio/speech",
            {},
            {
                "model": self.service.model,
                "voice": voice,
                "input": text,
                "speed": rate,
                "response_format": "pcm",
            },
        )
