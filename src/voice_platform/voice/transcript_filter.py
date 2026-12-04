"""Drop transcripts that are noise, not speech.

Speech-to-text models trained on subtitles (Whisper and friends) "hear" stock phrases in
line noise, music on hold or a TV in the background: "Thank you for watching", "Please
subscribe", a lone "you", or bracketed tags. Acting on them makes the agent answer things
nobody said, or cut itself off. Only phrases that a caller essentially never means are
dropped: short real answers ("Yes.", "Okay", "Two") are always kept.
"""

from __future__ import annotations

import re

# Whole-transcript matches (after lower-casing and trimming punctuation).
_NOISE_EXACT = {
    "you",
    "thank you for watching",
    "thanks for watching",
    "thank you so much for watching",
    "please subscribe",
    "subscribe",
    "like and subscribe",
    "bye bye",
    "the end",
    "music",
    "applause",
    "laughter",
    "silence",
    "blank_audio",
    "no speech",
    "inaudible",
}
# Anywhere in the transcript.
_NOISE_PARTS = (
    "subtitles by",
    "captions by",
    "transcribed by",
    "amara.org",
    "thanks for watching",
    "thank you for watching",
    "don't forget to subscribe",
    "www.",
    ".com/",
)
_TAG = re.compile(r"^[\[\(\*♪♫].*[\]\)\*♪♫]$")
_WORD = re.compile(r"[\w']+", re.UNICODE)


def is_noise(text: str) -> bool:
    """True when the transcript should be ignored as if nothing was said."""
    raw = text.strip()
    if not raw:
        return True
    if _TAG.match(raw):  # [MUSIC], (coughs), *noise*, ♪ ... ♪
        return True
    words = _WORD.findall(raw.lower())
    if not words:  # only punctuation or symbols: "...", "-", "♪"
        return True
    norm = " ".join(words).replace("_", " ")
    if norm in _NOISE_EXACT or norm.replace(" ", "_") in _NOISE_EXACT:
        return True
    low = raw.lower()
    if any(part in low for part in _NOISE_PARTS):
        return True
    # The same short phrase repeated is a decoding loop, not a caller ("Okay. Okay. Okay. Okay.").
    if len(words) >= 6 and len(set(words)) <= 2:
        return True
    return False
