"""Document search with an online embedding model.

The database keeps 1024 numbers per passage. Models that give fewer are filled up with zeros,
which changes nothing about how similar two passages are; models that give more are refused.
"""

from __future__ import annotations

import math

import httpx

from voice_platform.connections.online import OnlineService, ServiceError, read_json
from voice_platform.knowledge.ports import EmbeddingError, EmbedKind

BATCH = 32
# Numbers to ask for, for services that let you choose.
_ASK_FOR = {"openai": 1024, "gemini": 768}
# These models are told in words whether a text is a question or a passage.
_TOLD_IN_WORDS = {"embeddinggemma-2", "gemini-embedding-2"}


class OnlineEmbeddingProvider:
    def __init__(
        self, service: OnlineService, dimensions: int, client: httpx.AsyncClient | None = None
    ) -> None:
        self._service = service
        self._dims = dimensions
        self._client = client or service.client(30.0)

    @property
    def model_id(self) -> str:
        return f"{self._service.vendor}:{self._service.model}"

    @property
    def dimensions(self) -> int:
        return self._dims

    async def embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        if self._service.model in _TOLD_IN_WORDS:
            before = "task: search result | query: " if kind == "query" else "title: none | text: "
            texts = [before + t for t in texts]
        out: list[list[float]] = []
        try:
            for i in range(0, len(texts), BATCH):
                out.extend(await self._batch(texts[i : i + BATCH]))
        except ServiceError as exc:
            raise EmbeddingError(f"document search service: {exc}") from exc
        return out

    async def _batch(self, texts: list[str]) -> list[list[float]]:
        body: dict[str, object] = {"model": self._service.model, "input": texts}
        if self._service.vendor in _ASK_FOR:
            body["dimensions"] = _ASK_FOR[self._service.vendor]
        path = "/v2/embeddings" if self._service.style == "sarvam" else "/embeddings"
        data = read_json(await self._service.send(self._client, "POST", path, json=body))
        try:
            rows = sorted(data["data"], key=lambda row: int(row.get("index", 0)))
            vectors = [[float(x) for x in row["embedding"]] for row in rows]
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise EmbeddingError("document search service: unexpected answer") from exc
        if len(vectors) != len(texts) or any(not v for v in vectors):
            raise EmbeddingError("document search service: unexpected answer")
        if any(len(v) > self._dims for v in vectors):
            raise EmbeddingError(
                f"this model gives {len(vectors[0])} numbers per passage; "
                f"the platform can keep at most {self._dims}"
            )
        return [self._fit(v) for v in vectors]

    def _fit(self, v: list[float]) -> list[float]:
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v] + [0.0] * (self._dims - len(v))

    async def aclose(self) -> None:
        await self._client.aclose()
