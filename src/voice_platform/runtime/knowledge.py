"""What the runtime needs from the knowledge system: look up passages for a question.

The runtime depends only on this small interface; the knowledge module provides it
(voice_platform.knowledge.retrieval) and tests can pass a fake.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Snippet:
    source: str  # document title, for the agent's own reference (not read out)
    heading: str
    text: str
    similarity: float


class KnowledgeLookup(Protocol):
    async def lookup(self, question: str) -> list[Snippet]: ...


LOOKUP_TIMEOUT_S = 1.5
_SMALL_TALK = re.compile(
    r"^(yes|yeah|yep|no|nope|ok(ay)?|sure|thanks?( you)?|thank you|bye|goodbye|hello|hi|"
    r"hmm+|uh+|um+|right|correct|great|perfect)[.!?]*$",
    re.IGNORECASE,
)


def worth_looking_up(text: str) -> bool:
    """Skip lookups for "yes", "thanks" and other turns that can't be knowledge questions
    (saves ~0.1 s on those turns)."""
    t = text.strip()
    return len(t.split()) >= 2 and not _SMALL_TALK.match(t)
