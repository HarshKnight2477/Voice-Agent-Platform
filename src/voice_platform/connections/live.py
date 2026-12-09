"""The AI model and document search for processes that outlive a change of service (the API
and the background workers). Each request uses the service that is connected at that moment;
a document is read with one model from start to finish.
"""

from __future__ import annotations

import uuid

from voice_platform.connections.service import Cached, LiveServices, Services, Sessions
from voice_platform.knowledge.ports import EmbeddingProvider
from voice_platform.knowledge.retrieval import KnowledgeRetriever, SearchResult
from voice_platform.providers.embeddings.factory import build_embedding_provider, min_similarity
from voice_platform.providers.llm.factory import build_llm_provider
from voice_platform.runtime.llm import LLMProvider, LLMRequest, LLMResponse
from voice_platform.shared.config import Settings


class LiveLLM:
    name = "connected"

    def __init__(self, services: LiveServices, settings: Settings) -> None:
        self._services = services

        def make(now: Services) -> LLMProvider:
            return build_llm_provider(settings, now.think)

        self._cached = Cached(make)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return await self._cached.get(await self._services.current()).complete(request)


class LiveEmbedder:
    def __init__(self, services: LiveServices, settings: Settings) -> None:
        self._services = services

        def make(now: Services) -> EmbeddingProvider:
            return build_embedding_provider(settings, now.search)

        self._cached = Cached(make)

    async def __call__(self) -> EmbeddingProvider:
        return self._cached.get(await self._services.current())


class LiveRetriever(KnowledgeRetriever):
    def __init__(self, sm: Sessions, services: LiveServices, settings: Settings) -> None:
        self._sm = sm
        self._services = services
        self._settings = settings
        self._embedder_now = LiveEmbedder(services, settings)

    async def now(self) -> KnowledgeRetriever:
        embedder = await self._embedder_now()
        services = await self._services.current()
        return KnowledgeRetriever(
            self._sm, embedder, min_similarity=min_similarity(self._settings, services.search)
        )

    async def search(
        self, organization_id: uuid.UUID, kb_ids: list[uuid.UUID], question: str
    ) -> SearchResult:
        return await (await self.now()).search(organization_id, kb_ids, question)
