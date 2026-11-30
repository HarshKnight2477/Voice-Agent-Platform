"""/api/v1/voices: the voice catalog and short previews for the agent builder."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Response
from pydantic import BaseModel, Field

from voice_platform.api.dependencies import AppSettings, AuthContext, require
from voice_platform.api.errors import AppError
from voice_platform.tenancy.permissions import Permission
from voice_platform.voice.catalog import LOCAL_VOICES, VOICES_BY_ID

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
async def list_voices(_: AuthContext = require(Permission.AGENTS_READ)) -> list[VoiceOut]:
    return [
        VoiceOut(
            id=v.id,
            name=v.name,
            gender=v.gender,
            accent=v.accent,
            languages=list(v.languages),
            recommended=v.recommended,
        )
        for v in LOCAL_VOICES
    ]


@router.post("/voices/{voice_id}/preview", response_class=Response)
async def preview_voice(
    voice_id: str,
    body: PreviewRequest,
    settings: AppSettings,
    _: AuthContext = require(Permission.AGENTS_WRITE),
) -> Response:
    """A short sample in this voice (WAV). Text is capped, and the API's per-user rate
    limit applies, so this can't be used as a free speech service."""
    if voice_id not in VOICES_BY_ID:
        raise AppError(404, "not_found", "Voice not found.")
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
        raise AppError(
            503, "voice_unavailable", "Voice previews are unavailable right now."
        ) from None
    if r.status_code != 200:
        raise AppError(503, "voice_unavailable", "Voice previews are unavailable right now.")
    return Response(
        content=r.content,
        media_type="audio/wav",
        headers={"Cache-Control": "private, max-age=3600"},
    )
