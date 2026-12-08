"""Output guard: turn model text into something safe and natural to speak.

The prompt asks for short spoken replies, but the guard enforces it: no markdown, no lists,
no raw URLs or markup, and a hard length cap at a sentence boundary.
"""

from __future__ import annotations

import re

MAX_SPOKEN_CHARS = 420

_MARKDOWN = re.compile(r"(\*+|__|`+|#+\s|^\s*[-•]\s+|^\s*\d+\.\s+)", re.M)
_URL = re.compile(r"https?://\S+")
_TAGS = re.compile(r"<[^>]{1,200}>")
_SPACES = re.compile(r"\s+")
_LINE_END = re.compile(r"(?<=[^\s.!?,;:])[ \t]*\n+")  # a list without full stops
_CLOCK = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b(?!\s*[ap]\.?m)", re.IGNORECASE)
_RANGE = re.compile(r"(\b[AP]M)\s*[-\u2013\u2014]\s*(?=\d)")
_ZONE = re.compile(
    r"\s*\(?\b(?:in )?(?:the )?[A-Z][a-z]+/[A-Z][A-Za-z_]+\b(?: time(?: ?zone)?)?\)?"
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s")


# Emoji and pictographs: a voice can't say them, and some voices spell out their names.
_EMOJI = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f\u200d]")
# Small local models sometimes say their instruction out loud, then the line in quotes:
# 'Acknowledge the request and ask the party size. "Lovely, how many of you?"'.
_LEAKED_INSTRUCTION = re.compile(
    r'^\s*(?:acknowledge|ask|say|respond|reply|tell|confirm|greet|offer)\b[^"\u201c]*'
    r'["\u201c]([^"\u201d]{3,})["\u201d]\s*$',
    re.IGNORECASE | re.DOTALL,
)


def _clock(m: re.Match[str]) -> str:
    hour, minute = int(m[1]), m[2]
    return (
        f"{hour % 12 or 12}{'' if minute == '00' else ':' + minute} {'AM' if hour < 12 else 'PM'}"
    )


def to_speech(text: str, max_chars: int = MAX_SPOKEN_CHARS) -> str:
    leaked = _LEAKED_INSTRUCTION.match(text)
    out = leaked[1] if leaked else text
    out = _EMOJI.sub("", out)
    out = _TAGS.sub(" ", out)
    out = _URL.sub("the link on our website", out)
    out = _MARKDOWN.sub(" ", out)
    out = _LINE_END.sub(". ", out)  # also lets the first line be spoken without the rest
    out = _ZONE.sub("", out)
    out = _RANGE.sub(r"\1 to ", _CLOCK.sub(_clock, out))
    out = _SPACES.sub(" ", out).strip()
    out = re.sub(r"\s+([.,!?;:])", r"\1", out)
    if len(out) <= max_chars:
        return out
    # Cut at the last sentence end that fits; never mid-word.
    cut = out[:max_chars]
    ends = [m.start() for m in _SENTENCE_END.finditer(cut)]
    if ends:
        return cut[: ends[-1]].strip()
    return cut.rsplit(" ", 1)[0].rstrip(",;:") + "."


# Speech-to-text models (Whisper especially) sometimes loop on noise or silence:
# "All right. All right. All right. ..." A phrase repeated 3+ times in a row is collapsed
# to one; nobody says the same sentence three times running on a phone call. Single
# words are left alone: "one one one" is how people read out phone numbers.
_REPEATED_PHRASE = re.compile(r"(\b[^.!?,\s]+\s+[^.!?,]{1,58}?[.!?,]?)(?:\s*\1){2,}", re.IGNORECASE)


# "543 to one zero" in a phone number is a two. Not "10 to 2" or "500 to 600".
_DIGIT = r"(?:\d|zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_SPOKEN_TWO = re.compile(
    rf"(\b(?:\d{{3,}}|{_DIGIT}(?:[ ,.-]+{_DIGIT}){{2,}})[ ,.-]+)too?(?=[ ,.-]+{_DIGIT}\b)",
    re.IGNORECASE,
)


def clean_transcript(text: str) -> str:
    out = _SPOKEN_TWO.sub(r"\1two", " ".join(text.split()))
    for _ in range(3):  # nested loops ("ok. all right. ok. all right. ...")
        collapsed = _REPEATED_PHRASE.sub(r"\1", out)
        if collapsed == out:
            break
        out = collapsed
    return out.strip()
