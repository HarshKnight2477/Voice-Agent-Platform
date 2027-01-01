"""Rules for what the caller's words mean for the flow of the call, apart from their content:
have they finished, do they want the agent to stop, or is it only "uh-huh" or an echo?

English word lists. In other languages only the rules that need no list apply.
"""

from __future__ import annotations

import re
from typing import Any

from livekit.agents import llm

_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)*", re.UNICODE)

# One of these is enough to stop the agent, however short.
_STOP = {"stop", "wait", "no", "nope", "sorry", "excuse", "actually", "hang", "pause", "but"}
_GO_ON = {
    "uh", "huh", "mm", "hmm", "mhm", "mmhmm", "um", "ah", "oh", "ok", "okay", "yeah", "yes", "yep",
    "right", "sure", "alright", "cool", "great", "i", "see", "got", "it",
}  # fmt: skip
# Nobody ends a sentence with these.
_MORE_TO_COME = {
    "a", "an", "the", "my", "your", "our", "is", "are", "and", "or", "but", "because", "for",
    "to", "at", "with", "of", "from", "um", "uh", "i'd", "i'm", "it's", "if", "that's", "between",
}  # fmt: skip
_DIGITS = {
    "zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}  # fmt: skip
_ABOUT_A_NUMBER = re.compile(r"\b(phone|mobile|cell|contact|call ?back|my) number\b", re.IGNORECASE)
_SOUNDS_LIKE_A_DIGIT = {"to", "too", "for", "won", "ate"}
PHONE_DIGITS = 10
SPOKEN_CHARS_PER_SECOND = 14


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower().replace(chr(0x2019), "'"))  # typographic apostrophe


def unfinished(said: str, asked: str = "") -> bool:
    """The caller paused, but there is more to come: "my number is...", "a table for...", or
    a phone number that isn't complete. `asked`: the agent's last words."""
    w = words(said)
    if not w:
        return False
    if w[-1] in _MORE_TO_COME:
        return True
    if not _ABOUT_A_NUMBER.search(said) and not _ABOUT_A_NUMBER.search(asked):
        return False
    digits = 0
    for word in reversed(w):
        if not (word.isdigit() or word in _DIGITS or word in _SOUNDS_LIKE_A_DIGIT):
            break
        digits += len(word) if word.isdigit() else 1
    return 0 < digits < PHONE_DIGITS


def means_go_on(said: str, min_words: int) -> bool:
    """Said while the agent is talking: should it simply carry on?"""
    w = words(said)
    if min_words <= 0 or _STOP.intersection(w):
        return False
    return len(w) < min_words or (len(w) <= 4 and _GO_ON.issuperset(w))


def is_echo(said: str, spoken: str, *, overlapping: bool = True) -> bool:
    """The agent's own words, back through the caller's loudspeaker. Once the agent is quiet
    (not overlapping), a caller may well repeat a few of them: "ten to two, okay"."""
    heard, own = words(said), words(spoken)
    if len(heard) >= (2 if overlapping else 6) and f" {' '.join(heard)} " in f" {' '.join(own)} ":
        return True
    # Its last word may be cut short: "thanks for calling sun" of "... Sunrise Cafe".
    if overlapping and len(heard) >= 4 and f" {' '.join(heard)}" in f" {' '.join(own)}":
        return True
    # Speech-to-text drops a word here and there: "here are opening hours". Not with numbers in
    # it: "3 pm Thursday" is a caller choosing one of the times being read out.
    if overlapping and len(heard) >= 4 and not any(c.isdigit() for w in heard for c in w):
        rest = iter(own)
        if all(w in rest for w in heard):
            return True
    # Numbers are written differently by speech-to-text ("08:00", "8 o'clock").
    different = {w for w in heard if not any(c.isdigit() for c in w)}
    return len(different) >= (5 if overlapping else 7) and len(different & set(own)) >= 0.7 * len(
        different
    )


def answers_early(reply: str, speaking_for: float) -> bool:
    """The agent is at the question that ends its reply, so a short "yes" is the answer."""
    return reply.rstrip().endswith("?") and speaking_for > len(reply) / SPOKEN_CHARS_PER_SECOND - 3


class TurnEnd:
    """LiveKit's turn detector interface: after an unfinished sentence the agent waits for
    the longer of its two delays."""

    model = "word-rules"
    provider = "platform"

    async def unlikely_threshold(self, language: Any) -> float | None:
        return 0.5

    async def supports_language(self, language: Any) -> bool:
        return language is None or str(language).lower().startswith("en")

    async def predict_end_of_turn(
        self,
        chat_ctx: llm.ChatContext,
        *,
        timeout: float | None = None,  # noqa: ASYNC109 (LiveKit's interface)
    ) -> float:
        said = asked = ""
        for item in reversed(chat_ctx.items):
            if not isinstance(item, llm.ChatMessage):
                continue
            if item.role == "user" and not asked:
                said = f"{item.text_content or ''} {said}"
            elif item.role == "assistant":
                asked = item.text_content or ""
                break
        return 0.0 if unfinished(said, asked) else 1.0
