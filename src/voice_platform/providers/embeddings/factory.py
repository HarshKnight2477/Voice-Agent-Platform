"""Choose the EmbeddingProvider: the online service the operator connected, or else what the
settings say (EMBEDDING_PROVIDER)."""

from __future__ import annotations

from voice_platform.connections.online import OnlineService
from voice_platform.knowledge.ports import EmbeddingError, EmbeddingProvider, EmbedKind
from voice_platform.shared.config import Settings


class NoEmbeddingProvider:
    """EMBEDDING_PROVIDER=none, and nothing connected yet."""

    model_id = "none"

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    async def embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        raise EmbeddingError("no document search service is connected")


def build_embedding_provider(
    settings: Settings, service: OnlineService | None = None
) -> EmbeddingProvider:
    if service is not None:
        from voice_platform.providers.embeddings.online import OnlineEmbeddingProvider

        return OnlineEmbeddingProvider(service, settings.embedding_dimensions)
    if settings.embedding_provider == "none":
        return NoEmbeddingProvider(settings.embedding_dimensions)
    if settings.embedding_provider == "hashing":
        from voice_platform.providers.embeddings.hashing import HashingEmbeddingProvider

        return HashingEmbeddingProvider(settings.embedding_dimensions)
    from voice_platform.providers.embeddings.ollama_provider import OllamaEmbeddingProvider

    return OllamaEmbeddingProvider(settings)


def min_similarity(settings: Settings, service: OnlineService | None = None) -> float:
    """How similar a passage must be to a question to count. Every model has its own scale;
    the connection test measures it for an online one."""
    measured = service.options.get("min_similarity") if service else None
    if measured is None or settings.knowledge_min_similarity is not None:
        return settings.effective_min_similarity
    return float(measured)
