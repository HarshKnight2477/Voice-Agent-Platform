"""A stand-in embedding model with no download: hashed word and character-trigram counts.

It only captures shared words (no meaning), but it is deterministic, instant and good
enough for tests and for trying the pipeline before a real model is installed.
"""

from __future__ import annotations

import hashlib
import math
import re

from voice_platform.knowledge.ports import EmbedKind
from voice_platform.knowledge.text import STOPWORDS

_WORD = re.compile(r"[\w\u0900-\u0DFF]+", re.UNICODE)


class HashingEmbeddingProvider:
    def __init__(self, dimensions: int = 1024) -> None:
        self._dims = dimensions

    @property
    def model_id(self) -> str:
        return "hashing-v1"

    @property
    def dimensions(self) -> int:
        return self._dims

    def _vector(self, text: str) -> list[float]:
        v = [0.0] * self._dims
        # Common question words carry no meaning here; leaving them in drowns the content.
        words = [w.lower() for w in _WORD.findall(text) if w.lower() not in STOPWORDS]
        features = words + [w[i : i + 3] for w in words if len(w) > 3 for i in range(len(w) - 2)]
        for f in features:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
            v[h % self._dims] += 1.0 if (h >> 63) == 0 else -1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    async def embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        del kind
        return [self._vector(t) for t in texts]
