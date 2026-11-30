"""Choose the EmbeddingProvider from settings (EMBEDDING_PROVIDER)."""

from __future__ import annotations

from voice_platform.knowledge.ports import EmbeddingProvider
from voice_platform.shared.config import Settings


def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    if settings.embedding_provider == "hashing":
        from voice_platform.providers.embeddings.hashing import HashingEmbeddingProvider

        return HashingEmbeddingProvider(settings.embedding_dimensions)
    from voice_platform.providers.embeddings.ollama_provider import OllamaEmbeddingProvider

    return OllamaEmbeddingProvider(settings)
