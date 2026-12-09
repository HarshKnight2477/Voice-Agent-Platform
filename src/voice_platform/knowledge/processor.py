"""Background processing: read -> parse -> clean -> chunk -> embed -> store.

Jobs are claimed from the ids-only `knowledge_jobs` queue (FOR UPDATE SKIP LOCKED, so any
number of workers can run), then each document is processed inside its own organization's
database context. Parsing errors fail the document with a readable reason; model or
storage errors are retried with back-off.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.knowledge.models import KnowledgeChunk, KnowledgeDocument, KnowledgeJob
from voice_platform.knowledge.parsing import ParseError, chunk_sections
from voice_platform.knowledge.ports import EmbeddingError, EmbeddingProvider, FileStore
from voice_platform.knowledge.reader import read_document
from voice_platform.shared.logging import get_logger

log = get_logger(__name__)

MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(minutes=10)
MAX_CHUNKS = 2000

_CLAIM = text(
    """
    UPDATE knowledge_jobs SET status = 'running', locked_at = now(), attempts = attempts + 1
    WHERE id = (
        SELECT id FROM knowledge_jobs
        WHERE (status = 'queued' AND run_after <= now())
           OR (status = 'running' AND locked_at < now() - make_interval(mins => :stale))
        ORDER BY run_after
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, organization_id, document_id, attempts
    """
)


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    organization_id: uuid.UUID
    document_id: uuid.UUID
    attempts: int


async def claim_job(sm: async_sessionmaker[AsyncSession]) -> ClaimedJob | None:
    async with sm() as s, s.begin():
        row = (await s.execute(_CLAIM, {"stale": int(STALE_AFTER.total_seconds() // 60)})).first()
    return ClaimedJob(*row) if row else None


async def _finish_job(
    sm: async_sessionmaker[AsyncSession], job: ClaimedJob, status: str, retry_in: float = 0
) -> None:
    async with sm() as s, s.begin():
        values: dict[str, object] = {"status": status, "locked_at": None}
        if status == "queued":
            values["run_after"] = datetime.now(UTC) + timedelta(seconds=retry_in)
        await s.execute(update(KnowledgeJob).where(KnowledgeJob.id == job.id).values(**values))


async def process_job(
    sm: async_sessionmaker[AsyncSession],
    store: FileStore,
    embedder: EmbeddingProvider,
    job: ClaimedJob,
) -> str:
    """Returns the document's resulting status."""
    org = job.organization_id
    async with tenant_transaction(sm, org_id=org, user_id=None) as s:
        doc = await s.get(KnowledgeDocument, job.document_id, with_for_update=True)
        if doc is None or doc.deleted_at is not None:
            await _finish_job(sm, job, "done")
            return "deleted"
        doc.status = "processing"
        key, ctype, kb_id = doc.storage_key, doc.content_type, doc.knowledge_base_id

    try:
        data = await store.get(key)
        sections = await read_document(ctype, data)
        chunks = (await asyncio.to_thread(chunk_sections, sections))[:MAX_CHUNKS]
        to_embed = [c for c in chunks if not c.flagged]
        vectors = await embedder.embed(
            [f"{c.heading}\n{c.text}" if c.heading else c.text for c in to_embed], "document"
        )
    except ParseError as exc:
        await _set_failed(sm, org, job.document_id, str(exc))
        await _finish_job(sm, job, "failed")
        return "failed"
    except (EmbeddingError, OSError) as exc:
        if job.attempts < MAX_ATTEMPTS:
            log.warning("knowledge.retry", document_id=str(job.document_id), error=str(exc))
            await _set_status(sm, org, job.document_id, "pending", "Waiting to retry.")
            await _finish_job(sm, job, "queued", retry_in=30 * job.attempts)
            return "pending"
        await _set_failed(sm, org, job.document_id, "Couldn't process right now. Try again.")
        await _finish_job(sm, job, "failed")
        return "failed"

    by_ordinal = {c.ordinal: v for c, v in zip(to_embed, vectors, strict=True)}
    async with tenant_transaction(sm, org_id=org, user_id=None) as s:
        doc = await s.get(KnowledgeDocument, job.document_id, with_for_update=True)
        if doc is None or doc.deleted_at is not None:
            await _finish_job(sm, job, "done")
            return "deleted"
        await s.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
        for c in chunks:
            vec = by_ordinal.get(c.ordinal)
            s.add(
                KnowledgeChunk(
                    organization_id=org,
                    knowledge_base_id=kb_id,
                    document_id=doc.id,
                    ordinal=c.ordinal,
                    heading=c.heading,
                    text=c.text,
                    token_count=c.token_count,
                    flagged=c.flagged,
                    embedding=vec,
                    embedding_model=embedder.model_id if vec is not None else None,
                )
            )
        doc.status = "indexed"
        doc.error = None
        doc.chunk_count = len(chunks)
        doc.flagged_chunks = sum(1 for c in chunks if c.flagged)
        doc.embedding_model = embedder.model_id
        doc.indexed_at = datetime.now(UTC)
    await _finish_job(sm, job, "done")
    log.info(
        "knowledge.indexed",
        document_id=str(job.document_id),
        chunks=len(chunks),
        flagged=sum(1 for c in chunks if c.flagged),
    )
    return "indexed"


async def _set_status(
    sm: async_sessionmaker[AsyncSession],
    org: uuid.UUID,
    doc_id: uuid.UUID,
    status: str,
    error: str | None,
) -> None:
    async with tenant_transaction(sm, org_id=org, user_id=None) as s:
        doc = await s.get(KnowledgeDocument, doc_id, with_for_update=True)
        if doc is not None:
            doc.status = status
            doc.error = error[:300] if error else None


async def _set_failed(
    sm: async_sessionmaker[AsyncSession], org: uuid.UUID, doc_id: uuid.UUID, reason: str
) -> None:
    await _set_status(sm, org, doc_id, "failed", reason)


async def run_once(
    sm: async_sessionmaker[AsyncSession], store: FileStore, embedder: EmbeddingProvider
) -> bool:
    """Process one job if there is one. Returns whether a job was found."""
    job = await claim_job(sm)
    if job is None:
        return False
    try:
        await process_job(sm, store, embedder, job)
    except Exception as exc:  # never let one document stop the worker
        log.error("knowledge.job_crashed", document_id=str(job.document_id), error=repr(exc))
        await _set_failed(sm, job.organization_id, job.document_id, "Processing failed.")
        await _finish_job(sm, job, "failed")
    return True


async def run_worker(
    sm: async_sessionmaker[AsyncSession],
    store: FileStore,
    embedder: Callable[[], Awaitable[EmbeddingProvider]],
    stop: asyncio.Event,
    idle_seconds: float = 2.0,
) -> None:
    """embedder: asked before every document, because the model can be changed meanwhile."""
    log.info("knowledge.worker_started")
    while not stop.is_set():
        try:
            found = await run_once(sm, store, await embedder())
        except Exception as exc:  # database briefly unavailable, etc.
            log.error("knowledge.worker_error", error=type(exc).__name__)
            found = False
        if not found:
            try:
                await asyncio.wait_for(stop.wait(), timeout=idle_seconds)
            except TimeoutError:
                pass
