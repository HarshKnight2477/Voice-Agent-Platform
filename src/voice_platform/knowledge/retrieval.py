"""Hybrid search over a business's knowledge: meaning (vectors) + exact words (full text).

Two candidate lists, merged with reciprocal-rank fusion:
- vector: cosine similarity with the question's embedding (pgvector HNSW index)
- full text: any of the question's meaningful words ('simple' configuration, so Hindi,
  Hinglish and English behave the same), ranked by ts_rank
A passage is returned only if it is similar enough to the question; below that the agent is
told nothing matched, so it says it doesn't know rather than guessing.
Always filtered by the organization (row-level security) and the agent's knowledge bases.
Flagged passages (text aimed at an AI) are never returned.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.knowledge.ports import EmbeddingProvider
from voice_platform.knowledge.text import STOPWORDS
from voice_platform.runtime.knowledge import Snippet

CANDIDATES = 20
# Python's \w stops at Indic vowel signs (they are "marks"), which would split Hindi words
# like "रविवार" into pieces; include the Indic script blocks explicitly.
WORD = re.compile(r"[\w\u0900-\u0DFF]+", re.UNICODE)
RRF_K = 60


@dataclass(frozen=True)
class KnowledgeHit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    heading: str
    text: str
    similarity: float  # cosine similarity, 0..1
    keyword_match: bool


@dataclass(frozen=True)
class SearchResult:
    hits: list[KnowledgeHit]
    latency_ms: float
    candidates: int
    min_similarity: float = 0.0


def keyword_query(question: str) -> str:
    words = [w.lower() for w in WORD.findall(question)]
    keep = [w for w in words if len(w) > 1 and w not in STOPWORDS][:12]
    return " | ".join(dict.fromkeys(keep))


def _vector_literal(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


_SQL = text(
    """
    WITH vec AS (
        SELECT c.id, 1 - (c.embedding <=> CAST(:qvec AS vector)) AS sim,
               row_number() OVER (ORDER BY c.embedding <=> CAST(:qvec AS vector)) AS r
        FROM knowledge_chunks c
        WHERE c.knowledge_base_id = ANY(:kbs) AND NOT c.flagged
          AND c.embedding IS NOT NULL AND c.embedding_model = :model
        ORDER BY c.embedding <=> CAST(:qvec AS vector)
        LIMIT :n
    ),
    fts AS (
        SELECT c.id, row_number() OVER (ORDER BY ts_rank(c.search, q) DESC) AS r
        FROM knowledge_chunks c, to_tsquery('simple', :kw) q
        WHERE :kw <> '' AND c.knowledge_base_id = ANY(:kbs) AND NOT c.flagged
          AND c.search @@ q
        ORDER BY ts_rank(c.search, q) DESC
        LIMIT :n
    ),
    merged AS (
        SELECT coalesce(vec.id, fts.id) AS id,
               coalesce(1.0 / (:rrf + vec.r), 0) + coalesce(1.0 / (:rrf + fts.r), 0) AS score,
               fts.id IS NOT NULL AS kw
        FROM vec FULL OUTER JOIN fts ON vec.id = fts.id
    )
    SELECT c.id, c.document_id, d.title, c.heading, c.text,
           CASE WHEN c.embedding IS NULL OR c.embedding_model <> :model THEN 0
                ELSE 1 - (c.embedding <=> CAST(:qvec AS vector)) END AS sim,
           m.kw
    FROM merged m
    JOIN knowledge_chunks c ON c.id = m.id
    JOIN knowledge_documents d ON d.id = c.document_id AND d.deleted_at IS NULL
    ORDER BY m.score DESC
    LIMIT :n
    """
)


class KnowledgeRetriever:
    def __init__(
        self,
        sm: async_sessionmaker[AsyncSession],
        embedder: EmbeddingProvider,
        *,
        min_similarity: float,
        top_k: int = 4,
    ) -> None:
        self._sm = sm
        self._embedder = embedder
        self._min = min_similarity
        self._k = top_k

    async def search(
        self, organization_id: uuid.UUID, kb_ids: list[uuid.UUID], question: str
    ) -> SearchResult:
        started = time.perf_counter()
        if not kb_ids or not question.strip():
            return SearchResult([], 0.0, 0)
        [qvec] = await self._embedder.embed([question], "query")
        async with tenant_transaction(self._sm, org_id=organization_id, user_id=None) as s:
            rows = (
                await s.execute(
                    _SQL,
                    {
                        "qvec": _vector_literal(qvec),
                        "kbs": kb_ids,
                        "model": self._embedder.model_id,
                        "kw": keyword_query(question),
                        "n": CANDIDATES,
                        "rrf": RRF_K,
                    },
                )
            ).all()
        hits = []
        for cid, did, title, heading, body, sim, kw in rows:
            sim = float(sim or 0.0)
            # Keyword matches get a little slack: an exact dish or product name is strong
            # evidence even when the wording around it differs.
            if sim >= self._min or (kw and sim >= self._min * 0.5):
                hits.append(KnowledgeHit(cid, did, title, heading, body, round(sim, 3), bool(kw)))
            if len(hits) == self._k:
                break
        return SearchResult(hits, (time.perf_counter() - started) * 1000, len(rows), self._min)


class CallKnowledge:
    """The runtime's KnowledgeLookup for one call: fixed organization and knowledge bases."""

    def __init__(
        self, retriever: KnowledgeRetriever, organization_id: uuid.UUID, kb_ids: list[uuid.UUID]
    ) -> None:
        self._retriever = retriever
        self._org = organization_id
        self._kbs = kb_ids

    async def lookup(self, question: str) -> list[Snippet]:
        result = await self._retriever.search(self._org, self._kbs, question)
        return [Snippet(h.document_title, h.heading, h.text, h.similarity) for h in result.hits]
