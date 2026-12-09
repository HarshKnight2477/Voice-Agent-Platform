"""Knowledge bases and documents: add, list, remove, re-index (control plane)."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import PurePath

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from voice_platform.knowledge.models import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeJob,
)
from voice_platform.knowledge.parsing import CONTENT_TYPES, sniff_matches
from voice_platform.knowledge.ports import FileStore

MAX_TEXT_CHARS = 200_000


class KnowledgeError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _now() -> datetime:
    return datetime.now(UTC)


async def create_knowledge_base(
    s: AsyncSession, *, org_id: uuid.UUID, name: str, description: str
) -> KnowledgeBase:
    kb = KnowledgeBase(organization_id=org_id, name=name, description=description)
    s.add(kb)
    await s.flush()
    await s.refresh(kb)
    return kb


async def get_knowledge_base(s: AsyncSession, kb_id: uuid.UUID) -> KnowledgeBase:
    kb = await s.scalar(
        select(KnowledgeBase).where(KnowledgeBase.id == kb_id, KnowledgeBase.deleted_at.is_(None))
    )
    if kb is None:  # also another organization's: row-level security hides it
        raise KnowledgeError("not_found", "Knowledge base not found.", 404)
    return kb


async def delete_knowledge_base(s: AsyncSession, store: FileStore, kb_id: uuid.UUID) -> None:
    kb = await get_knowledge_base(s, kb_id)
    docs = list(
        await s.scalars(
            select(KnowledgeDocument).where(
                KnowledgeDocument.knowledge_base_id == kb_id,
                KnowledgeDocument.deleted_at.is_(None),
            )
        )
    )
    for doc in docs:
        await _remove_document(s, store, doc)
    kb.deleted_at = _now()


def _detect_type(filename: str, declared: str | None) -> str:
    ext = PurePath(filename).suffix.lower()
    ctype = CONTENT_TYPES.get(ext)
    if ctype is None:
        raise KnowledgeError(
            "unsupported_type",
            "Upload a PDF, Word (.docx), text, Markdown, CSV or HTML file.",
            415,
        )
    del declared  # the browser's claim is ignored; the extension and the bytes decide
    return ctype


async def add_document(
    s: AsyncSession,
    store: FileStore,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    kb_id: uuid.UUID,
    source_type: str,
    title: str,
    data: bytes,
    filename: str | None = None,
    content_type: str | None = None,
    source_url: str | None = None,
    max_bytes: int,
    max_documents: int,
    max_total_bytes: int,
) -> KnowledgeDocument:
    await get_knowledge_base(s, kb_id)
    if not data:
        raise KnowledgeError("empty", "The document is empty.", 422)
    if len(data) > max_bytes:
        raise KnowledgeError(
            "too_large", f"Documents can be up to {max_bytes // (1024 * 1024)} MB.", 413
        )
    if source_type == "upload":
        assert filename is not None
        content_type = _detect_type(filename, content_type)
    assert content_type is not None
    if not sniff_matches(content_type, data):
        raise KnowledgeError("content_mismatch", "The file's contents don't match its type.", 415)
    sha = hashlib.sha256(data).hexdigest()
    duplicate = await s.scalar(
        select(KnowledgeDocument.id).where(
            KnowledgeDocument.knowledge_base_id == kb_id,
            KnowledgeDocument.sha256 == sha,
            KnowledgeDocument.deleted_at.is_(None),
        )
    )
    if duplicate is not None:
        raise KnowledgeError("duplicate", "This document is already in the knowledge base.", 409)

    count, total = (
        await s.execute(
            select(func.count(), func.coalesce(func.sum(KnowledgeDocument.size_bytes), 0)).where(
                KnowledgeDocument.deleted_at.is_(None)  # row-level security: this business's
            )
        )
    ).one()
    if count >= max_documents or int(total) + len(data) > max_total_bytes:
        raise KnowledgeError(
            "storage_full",
            f"You can keep {max_documents} documents and {max_total_bytes // 1024**2} MB. Remove "
            "some you no longer need first.",
            409,
        )

    doc_id = uuid.uuid4()
    ext = {v: k for k, v in CONTENT_TYPES.items()}.get(content_type, ".bin")
    key = f"{org_id.hex}/{doc_id.hex}{ext}"  # ids only, never the original file name
    doc = KnowledgeDocument(
        id=doc_id,
        organization_id=org_id,
        knowledge_base_id=kb_id,
        source_type=source_type,
        title=title[:200],
        filename=(PurePath(filename).name[:255] if filename else None),
        content_type=content_type,
        source_url=source_url,
        size_bytes=len(data),
        sha256=sha,
        storage_key=key,
        status="pending",
        created_by_user_id=user_id,
    )
    s.add(doc)
    s.add(KnowledgeJob(organization_id=org_id, document_id=doc_id))
    await s.flush()
    await store.put(key, data)  # if this fails the transaction rolls back
    await s.refresh(doc)
    return doc


async def get_document(s: AsyncSession, doc_id: uuid.UUID) -> KnowledgeDocument:
    doc = await s.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == doc_id, KnowledgeDocument.deleted_at.is_(None)
        )
    )
    if doc is None:
        raise KnowledgeError("not_found", "Document not found.", 404)
    return doc


async def _remove_document(s: AsyncSession, store: FileStore, doc: KnowledgeDocument) -> None:
    await s.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
    doc.deleted_at = _now()
    doc.chunk_count = 0
    await store.delete(doc.storage_key)


async def delete_document(s: AsyncSession, store: FileStore, doc_id: uuid.UUID) -> None:
    await _remove_document(s, store, await get_document(s, doc_id))


async def reindex_document(s: AsyncSession, doc_id: uuid.UUID) -> KnowledgeDocument:
    doc = await get_document(s, doc_id)
    if doc.status in ("pending", "processing"):
        raise KnowledgeError("busy", "This document is already being processed.", 409)
    doc.status = "pending"
    doc.error = None
    s.add(KnowledgeJob(organization_id=doc.organization_id, document_id=doc.id))
    await s.flush()
    await s.refresh(doc)
    return doc
