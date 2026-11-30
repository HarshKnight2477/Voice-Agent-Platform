"""Ports for the knowledge system: embeddings and document storage."""

from __future__ import annotations

from typing import Literal, Protocol

EmbedKind = Literal["document", "query"]


class EmbeddingError(Exception):
    """The embedding model is unavailable or failed. Safe to log."""


class EmbeddingProvider(Protocol):
    @property
    def model_id(self) -> str:
        """Stored with every chunk, so a model change can be detected and re-indexed."""
        ...

    @property
    def dimensions(self) -> int: ...

    async def embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        """One vector per text, in order. `kind` lets models that use different prompts
        for passages and questions do so."""
        ...


class FileStore(Protocol):
    """Where original uploads live (local folder now, S3-compatible storage later)."""

    async def put(self, key: str, data: bytes) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None: ...
