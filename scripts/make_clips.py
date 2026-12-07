"""Re-record the spoken fallback sentences (src/voice_platform/voice/audio).

Needs the local text-to-speech server: docker compose --profile speech up -d tts

  uv run python scripts/make_clips.py
"""

from __future__ import annotations

import wave

import httpx

from voice_platform.shared.config import get_settings
from voice_platform.voice.clips import CLIP_DIR, CLIP_TEXT

RATE = 24000


def main() -> None:
    s = get_settings()
    CLIP_DIR.mkdir(exist_ok=True)
    for clip, text in CLIP_TEXT.items():
        r = httpx.post(
            f"{s.local_tts_url}/audio/speech",
            json={
                "model": "kokoro",
                "voice": s.local_tts_voice,
                "input": text,
                "response_format": "pcm",
            },
            timeout=120,
        )
        r.raise_for_status()
        with wave.open(str(CLIP_DIR / f"{clip.value}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(r.content)
        print(f"{clip.value}: {len(r.content) / 2 / RATE:.1f}s")


if __name__ == "__main__":
    main()
