"""Short recorded sentences for when the agent can't speak for itself.

They play from files shipped with the platform, so the caller hears a person-like voice and
not silence even when text-to-speech, the model and the database are all down.
Re-record with scripts/make_clips.py (uses the local text-to-speech server). English only.
"""

from __future__ import annotations

import wave
from collections.abc import AsyncIterator
from enum import StrEnum
from pathlib import Path

from livekit import rtc

CLIP_DIR = Path(__file__).parent / "audio"


class Clip(StrEnum):
    ONE_MOMENT = "one_moment"
    TROUBLE_GOODBYE = "trouble_goodbye"
    TROUBLE_TRANSFER = "trouble_transfer"
    NOT_TAKING_CALLS = "not_taking_calls"
    LINES_BUSY = "lines_busy"


CLIP_TEXT = {
    Clip.ONE_MOMENT: "Sorry, one moment please.",
    Clip.TROUBLE_GOODBYE: (
        "I'm sorry, our phone system is having trouble right now. "
        "Please call back in a few minutes. Goodbye."
    ),
    Clip.TROUBLE_TRANSFER: (
        "I'm sorry, I'm having some technical trouble. "
        "Let me put you through to someone who can help."
    ),
    Clip.NOT_TAKING_CALLS: (
        "Sorry, this number isn't taking calls right now. Please try again later."
    ),
    Clip.LINES_BUSY: (
        "Sorry, all our lines are busy right now. Please call back in a few minutes. Goodbye."
    ),
}


async def clip_audio(clip: Clip) -> AsyncIterator[rtc.AudioFrame]:
    with wave.open(str(CLIP_DIR / f"{clip.value}.wav"), "rb") as w:
        rate, channels = w.getframerate(), w.getnchannels()
        samples = rate // 50  # 20 ms frames
        while data := w.readframes(samples):
            n = len(data) // (2 * channels)
            yield rtc.AudioFrame(data, rate, channels, n)
