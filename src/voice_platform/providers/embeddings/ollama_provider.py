"""Embeddings from a local Ollama model (default bge-m3: free, multilingual incl. Hindi,
1024 dimensions). Ollama API checked 2026-11-30: POST /api/embed {model, input: [..]}
-> {"embeddings": [[...], ...]}."""

from __future__ import annotations

import httpx

from voice_platform.knowledge.ports import EmbeddingError, EmbedKind
from voice_platform.shared.config import Settings

BATCH = 32


class OllamaEmbeddingProvider:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._model = settings.embedding_model
        self._dims = settings.embedding_dimensions
        self._keep_alive = settings.ollama_keep_alive
        # On a single small GPU the chat model and the embedding model would evict each
        # other on every turn (seconds each time). EMBEDDING_ON_CPU keeps embeddings on the
        # CPU so the chat model stays loaded on the GPU.
        self._options = {"options": {"num_gpu": 0}} if settings.embedding_on_cpu else {}
        self._client = client or httpx.AsyncClient(
            base_url=settings.ollama_base_url, timeout=httpx.Timeout(60.0, connect=2.0)
        )

    @property
    def model_id(self) -> str:
        return f"ollama:{self._model}"

    @property
    def dimensions(self) -> int:
        return self._dims

    async def embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        del kind  # bge-m3 uses the same encoding for passages and questions
        out: list[list[float]] = []
        for i in range(0, len(texts), BATCH):
            batch = texts[i : i + BATCH]
            try:
                r = await self._client.post(
                    "/api/embed",
                    json={
                        "model": self._model,
                        "input": batch,
                        "keep_alive": self._keep_alive,
                        **self._options,
                    },
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise EmbeddingError(f"embedding model unreachable: {type(exc).__name__}") from exc
            if r.status_code != 200:
                raise EmbeddingError(f"embedding model error: HTTP {r.status_code}")
            vectors = r.json().get("embeddings") or []
            if len(vectors) != len(batch) or any(len(v) != self._dims for v in vectors):
                raise EmbeddingError(
                    f"embedding model returned an unexpected shape (expected {self._dims} dims)"
                )
            out.extend([float(x) for x in v] for v in vectors)
        return out

    async def aclose(self) -> None:
        await self._client.aclose()
