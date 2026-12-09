"""/api/v1/voices: the voice catalog and short previews for the agent builder."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from voice_platform.api.dependencies import (
    AppSettings,
    AuthContext,
    ConnectedServices,
    Limiter,
    rate_limit,
    require,
)
from voice_platform.api.errors import AppError
from voice_platform.connections.online import OnlineService, ServiceError
from voice_platform.providers.speech.online import OnlineSpeech, to_wav
from voice_platform.shared.config import Settings
from voice_platform.tenancy.permissions import Permission
from voice_platform.usage.spending import Spending
from voice_platform.voice.catalog import Voice, voices_for

router = APIRouter(prefix="/api/v1", tags=["voices"])


class VoiceOut(BaseModel):
    id: str
    name: str
    gender: str
    accent: str
    languages: list[str]
    recommended: bool


class PreviewRequest(BaseModel):
    text: str = Field(
        default="Hi, thanks for calling. How can I help you today?", min_length=1, max_length=200
    )
    speaking_rate: float = Field(default=1.0, ge=0.7, le=1.3)


@router.get("/voices")
async def list_voices(
    live: ConnectedServices, _: AuthContext = require(Permission.AGENTS_READ)
) -> list[VoiceOut]:
    """The voices of the service that speaks for the platform right now."""
    return [
        VoiceOut(
            id=v.id,
            name=v.name,
            gender=v.gender,
            accent=v.accent,
            languages=list(v.languages),
            recommended=v.recommended,
        )
        for v in voices_for((await live.current()).speak)
    ]


def _unavailable() -> AppError:
    return AppError(503, "voice_unavailable", "Voice previews are unavailable right now.")


@router.post("/voices/{voice_id}/preview", response_class=Response)
async def preview_voice(
    voice_id: str,
    body: PreviewRequest,
    request: Request,
    settings: AppSettings,
    live: ConnectedServices,
    limiter: Limiter,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> Response:
    """A short sample in this voice (WAV). Text is capped and samples per hour are limited, so
    this can't be used as a free speech service."""
    service = (await live.current()).speak
    voice = next((v for v in voices_for(service) if v.id == voice_id), None)
    if voice is None:
        raise AppError(404, "not_found", "Voice not found.")
    await rate_limit(limiter, f"preview:{ctx.organization_id}", limit=120, window_seconds=3600)
    if service is not None:
        sound = await _online_sample(service, voice, body)
        spending: Spending = request.app.state.spending
        await spending.add(ctx.organization_id, "voice_sample", spoken_characters=len(body.text))
    elif settings.speech_provider == "none":
        raise _unavailable()
    else:
        sound = await _local_sample(settings, voice_id, body)
    return Response(
        content=sound, media_type="audio/wav", headers={"Cache-Control": "private, max-age=3600"}
    )


async def _online_sample(service: OnlineService, voice: Voice, body: PreviewRequest) -> bytes:
    speech = OnlineSpeech(service)
    try:
        parts = speech.speak(
            body.text, voice=voice.id, language=voice.languages[0], rate=body.speaking_rate
        )
        return to_wav(b"".join([part async for part in parts]))
    except ServiceError:
        raise _unavailable() from None
    finally:
        await speech.aclose()


async def _local_sample(settings: Settings, voice_id: str, body: PreviewRequest) -> bytes:
    try:
        async with httpx.AsyncClient(base_url=settings.local_tts_url, timeout=20) as client:
            r = await client.post(
                "/audio/speech",
                json={
                    "model": "kokoro",
                    "voice": voice_id,
                    "input": body.text,
                    "speed": body.speaking_rate,
                    "response_format": "wav",
                },
            )
    except httpx.HTTPError:
        raise _unavailable() from None
    if r.status_code != 200:
        raise _unavailable()
    return r.content
