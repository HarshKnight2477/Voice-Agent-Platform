"""/api/v1/knowledge-bases and /api/v1/knowledge-documents: what an agent can answer from.

Uploads are checked (type by extension and by content, size), stored under id-only keys,
and processed in the background; the document's status shows progress. Website pages are
fetched with SSRF protection. The search and test endpoints let a business check what the
agent will find and say before publishing.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.agents.models import Agent, AgentConfiguration
from voice_platform.api.dependencies import (
    AppSettings,
    AuthContext,
    Limiter,
    Meta,
    SessionMaker,
    rate_limit,
    require,
)
from voice_platform.api.errors import AppError
from voice_platform.api.pagination import (
    DEFAULT_LIMIT,
    Cursor,
    Limit,
    Page,
    apply_keyset,
    encode_cursor,
)
from voice_platform.audit.models import AuditLog
from voice_platform.calls.service import CallSetupError, check_allowance
from voice_platform.identity.service import RequestMeta
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.knowledge import service
from voice_platform.knowledge.fetch import FetchError, fetch_page
from voice_platform.knowledge.models import KnowledgeBase, KnowledgeChunk, KnowledgeDocument
from voice_platform.knowledge.ports import EmbeddingError, FileStore
from voice_platform.knowledge.retrieval import CallKnowledge, KnowledgeRetriever
from voice_platform.shared.config import Settings
from voice_platform.shared.rate_limit import RateLimiter
from voice_platform.tenancy.permissions import Permission
from voice_platform.usage.limits import Limits
from voice_platform.usage.spending import Spending

router = APIRouter(prefix="/api/v1", tags=["knowledge"])


def get_store(request: Request) -> FileStore:
    store: FileStore = request.app.state.knowledge_store
    return store


def get_retriever(request: Request) -> KnowledgeRetriever:
    retriever: KnowledgeRetriever = request.app.state.knowledge_retriever
    return retriever


Store = Annotated[FileStore, Depends(get_store)]
Retriever = Annotated[KnowledgeRetriever, Depends(get_retriever)]


def _err(exc: service.KnowledgeError) -> AppError:
    return AppError(exc.status, exc.code, exc.message)


def _audit(
    s: AsyncSession,
    ctx: AuthContext,
    meta: RequestMeta,
    action: str,
    target_type: str,
    target: uuid.UUID,
    details: dict[str, Any] | None = None,
) -> None:
    s.add(
        AuditLog(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            action=action,
            target_type=target_type,
            target_id=str(target),
            ip_address=meta.ip,
            request_id=meta.request_id,
            details=details or {},
        )
    )


# ---------------------------------------------------------------- schemas


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)


class KnowledgeBaseOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    created_at: datetime


class DocumentOut(BaseModel):
    id: uuid.UUID
    knowledge_base_id: uuid.UUID
    source_type: str
    title: str
    filename: str | None
    source_url: str | None
    content_type: str
    size_bytes: int
    status: str  # pending | processing | indexed | failed
    error: str | None
    chunk_count: int
    flagged_chunks: int
    created_at: datetime
    indexed_at: datetime | None


class UrlDocumentCreate(BaseModel):
    url: str = Field(min_length=8, max_length=2048, examples=["https://example.in/menu"])
    title: str | None = Field(default=None, max_length=200)


class TextDocumentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=service.MAX_TEXT_CHARS)


class ChunkOut(BaseModel):
    ordinal: int
    heading: str
    text: str
    token_count: int
    flagged: bool


class SearchRequest(BaseModel):
    question: str = Field(min_length=2, max_length=500)


class SearchHitOut(BaseModel):
    document_id: uuid.UUID
    document_title: str
    heading: str
    text: str
    similarity: float
    keyword_match: bool


class SearchOut(BaseModel):
    hits: list[SearchHitOut]
    latency_ms: float
    min_similarity: float


class TestRequest(BaseModel):
    agent_id: uuid.UUID
    question: str = Field(min_length=2, max_length=500)


class TestOut(BaseModel):
    answer: str
    used: list[SearchHitOut]


def _kb_out(kb: KnowledgeBase) -> KnowledgeBaseOut:
    return KnowledgeBaseOut(
        id=kb.id, name=kb.name, description=kb.description, created_at=kb.created_at
    )


def _doc_out(d: KnowledgeDocument) -> DocumentOut:
    return DocumentOut(
        id=d.id,
        knowledge_base_id=d.knowledge_base_id,
        source_type=d.source_type,
        title=d.title,
        filename=d.filename,
        source_url=d.source_url,
        content_type=d.content_type,
        size_bytes=d.size_bytes,
        status=d.status,
        error=d.error,
        chunk_count=d.chunk_count,
        flagged_chunks=d.flagged_chunks,
        created_at=d.created_at,
        indexed_at=d.indexed_at,
    )


# ---------------------------------------------------------------- knowledge bases


@router.post("/knowledge-bases", status_code=status.HTTP_201_CREATED)
async def create_knowledge_base(
    body: KnowledgeBaseCreate,
    sm: SessionMaker,
    meta: Meta,
    ctx: AuthContext = require(Permission.KNOWLEDGE_WRITE),
) -> KnowledgeBaseOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        kb = await service.create_knowledge_base(
            s, org_id=ctx.organization_id, name=body.name, description=body.description
        )
        _audit(s, ctx, meta, "knowledge_base.created", "knowledge_base", kb.id)
        return _kb_out(kb)


@router.get("/knowledge-bases")
async def list_knowledge_bases(
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.KNOWLEDGE_READ),
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Page[KnowledgeBaseOut]:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        stmt = select(KnowledgeBase).where(KnowledgeBase.deleted_at.is_(None))
        rows = list(
            await s.scalars(
                apply_keyset(stmt, KnowledgeBase.created_at, KnowledgeBase.id, cursor, limit)
            )
        )
    page = rows[:limit]
    return Page(
        data=[_kb_out(k) for k in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None,
    )


@router.get("/knowledge-bases/{kb_id}")
async def get_knowledge_base(
    kb_id: uuid.UUID, sm: SessionMaker, ctx: AuthContext = require(Permission.KNOWLEDGE_READ)
) -> KnowledgeBaseOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            return _kb_out(await service.get_knowledge_base(s, kb_id))
        except service.KnowledgeError as exc:
            raise _err(exc) from None


@router.delete("/knowledge-bases/{kb_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_knowledge_base(
    kb_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    store: Store,
    ctx: AuthContext = require(Permission.KNOWLEDGE_WRITE),
) -> None:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await service.delete_knowledge_base(s, store, kb_id)
        except service.KnowledgeError as exc:
            raise _err(exc) from None
        _audit(s, ctx, meta, "knowledge_base.deleted", "knowledge_base", kb_id)


# ---------------------------------------------------------------- documents


async def _may_read(limiter: RateLimiter, ctx: AuthContext) -> None:
    """Reading a document costs time, and money with an online search model."""
    await rate_limit(limiter, f"documents:{ctx.organization_id}", limit=120, window_seconds=3600)


async def _add(
    sm: SessionMaker,
    store: FileStore,
    ctx: AuthContext,
    meta: RequestMeta,
    settings: Settings,
    limiter: RateLimiter,
    kb_id: uuid.UUID,
    **kw: Any,
) -> DocumentOut:
    await _may_read(limiter, ctx)
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            doc = await service.add_document(
                s,
                store,
                org_id=ctx.organization_id,
                user_id=ctx.user_id,
                kb_id=kb_id,
                max_bytes=settings.knowledge_max_upload_mb * 1024**2,
                max_documents=settings.knowledge_max_documents,
                max_total_bytes=settings.knowledge_max_total_mb * 1024**2,
                **kw,
            )
        except service.KnowledgeError as exc:
            raise _err(exc) from None
        _audit(
            s, ctx, meta, "knowledge_document.added", "knowledge_document", doc.id,
            {"source": doc.source_type, "bytes": doc.size_bytes},
        )  # fmt: skip
        return _doc_out(doc)


@router.post("/knowledge-bases/{kb_id}/documents", status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    kb_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    store: Store,
    settings: AppSettings,
    limiter: Limiter,
    file: Annotated[UploadFile, File(description="PDF, DOCX, TXT, MD, CSV or HTML")],
    title: Annotated[str | None, Form(max_length=200)] = None,
    ctx: AuthContext = require(Permission.KNOWLEDGE_WRITE),
) -> DocumentOut:
    data = await file.read(settings.knowledge_max_upload_mb * 1024**2 + 1)
    name = file.filename or "upload"
    return await _add(
        sm, store, ctx, meta, settings, limiter, kb_id,
        source_type="upload", title=title or name, data=data, filename=name,
        content_type=file.content_type,
    )  # fmt: skip


@router.post("/knowledge-bases/{kb_id}/documents/url", status_code=status.HTTP_202_ACCEPTED)
async def add_web_page(
    kb_id: uuid.UUID,
    body: UrlDocumentCreate,
    sm: SessionMaker,
    meta: Meta,
    store: Store,
    settings: AppSettings,
    limiter: Limiter,
    ctx: AuthContext = require(Permission.KNOWLEDGE_WRITE),
) -> DocumentOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await service.get_knowledge_base(s, kb_id)  # check before fetching anything
        except service.KnowledgeError as exc:
            raise _err(exc) from None
    try:
        page = await fetch_page(body.url)
    except FetchError as exc:
        raise AppError(422, "fetch_failed", str(exc)) from None
    return await _add(
        sm, store, ctx, meta, settings, limiter, kb_id,
        source_type="url", title=body.title or page.url, data=page.data,
        content_type=page.content_type, source_url=page.url,
    )  # fmt: skip


@router.post("/knowledge-bases/{kb_id}/documents/text", status_code=status.HTTP_202_ACCEPTED)
async def add_text(
    kb_id: uuid.UUID,
    body: TextDocumentCreate,
    sm: SessionMaker,
    meta: Meta,
    store: Store,
    settings: AppSettings,
    limiter: Limiter,
    ctx: AuthContext = require(Permission.KNOWLEDGE_WRITE),
) -> DocumentOut:
    return await _add(
        sm, store, ctx, meta, settings, limiter, kb_id,
        source_type="text", title=body.title, data=body.text.encode(),
        content_type="text/markdown",
    )  # fmt: skip


@router.get("/knowledge-bases/{kb_id}/documents")
async def list_documents(
    kb_id: uuid.UUID,
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.KNOWLEDGE_READ),
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Page[DocumentOut]:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await service.get_knowledge_base(s, kb_id)
        except service.KnowledgeError as exc:
            raise _err(exc) from None
        stmt = select(KnowledgeDocument).where(
            KnowledgeDocument.knowledge_base_id == kb_id, KnowledgeDocument.deleted_at.is_(None)
        )
        rows = list(
            await s.scalars(
                apply_keyset(
                    stmt, KnowledgeDocument.created_at, KnowledgeDocument.id, cursor, limit
                )
            )
        )
    page = rows[:limit]
    return Page(
        data=[_doc_out(d) for d in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None,
    )


@router.get("/knowledge-documents/{doc_id}")
async def get_document(
    doc_id: uuid.UUID, sm: SessionMaker, ctx: AuthContext = require(Permission.KNOWLEDGE_READ)
) -> DocumentOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            return _doc_out(await service.get_document(s, doc_id))
        except service.KnowledgeError as exc:
            raise _err(exc) from None


@router.get("/knowledge-documents/{doc_id}/chunks")
async def list_chunks(
    doc_id: uuid.UUID,
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.KNOWLEDGE_READ),
    flagged_only: bool = False,
) -> list[ChunkOut]:
    """How the document was split (first 200 passages). `flagged_only` shows passages held
    back because they look like instructions aimed at an AI."""
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await service.get_document(s, doc_id)
        except service.KnowledgeError as exc:
            raise _err(exc) from None
        stmt = select(KnowledgeChunk).where(KnowledgeChunk.document_id == doc_id)
        if flagged_only:
            stmt = stmt.where(KnowledgeChunk.flagged.is_(True))
        rows = list(await s.scalars(stmt.order_by(KnowledgeChunk.ordinal).limit(200)))
    return [
        ChunkOut(
            ordinal=c.ordinal,
            heading=c.heading,
            text=c.text,
            token_count=c.token_count,
            flagged=c.flagged,
        )
        for c in rows
    ]


@router.delete("/knowledge-documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    doc_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    store: Store,
    ctx: AuthContext = require(Permission.KNOWLEDGE_WRITE),
) -> None:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await service.delete_document(s, store, doc_id)
        except service.KnowledgeError as exc:
            raise _err(exc) from None
        _audit(s, ctx, meta, "knowledge_document.deleted", "knowledge_document", doc_id)


@router.post("/knowledge-documents/{doc_id}/reindex", status_code=status.HTTP_202_ACCEPTED)
async def reindex_document(
    doc_id: uuid.UUID,
    sm: SessionMaker,
    limiter: Limiter,
    ctx: AuthContext = require(Permission.KNOWLEDGE_WRITE),
) -> DocumentOut:
    await _may_read(limiter, ctx)
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            return _doc_out(await service.reindex_document(s, doc_id))
        except service.KnowledgeError as exc:
            raise _err(exc) from None


# ---------------------------------------------------------------- testing


def _hits_out(hits: list[Any]) -> list[SearchHitOut]:
    return [
        SearchHitOut(
            document_id=h.document_id,
            document_title=h.document_title,
            heading=h.heading,
            text=h.text,
            similarity=h.similarity,
            keyword_match=h.keyword_match,
        )
        for h in hits
    ]


@router.post("/knowledge-bases/{kb_id}/search")
async def search_knowledge(
    kb_id: uuid.UUID,
    body: SearchRequest,
    sm: SessionMaker,
    retriever: Retriever,
    limiter: Limiter,
    ctx: AuthContext = require(Permission.KNOWLEDGE_READ),
) -> SearchOut:
    """What the agent would find for this question."""
    await rate_limit(limiter, f"search:{ctx.organization_id}", limit=300, window_seconds=3600)
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await service.get_knowledge_base(s, kb_id)
        except service.KnowledgeError as exc:
            raise _err(exc) from None
    try:
        result = await retriever.search(ctx.organization_id, [kb_id], body.question)
    except EmbeddingError:
        raise AppError(503, "search_unavailable", "Search is unavailable right now.") from None
    return SearchOut(
        hits=_hits_out(result.hits),
        latency_ms=round(result.latency_ms, 1),
        min_similarity=result.min_similarity,
    )


@router.post("/knowledge/test")
async def test_answer(
    body: TestRequest,
    request: Request,
    sm: SessionMaker,
    retriever: Retriever,
    settings: AppSettings,
    limiter: Limiter,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> TestOut:
    """Ask an agent (its current draft) one question and see the answer and the passages it
    used. Uses the real model, so it reflects what a caller would hear."""
    from voice_platform.runtime.session import CallSession, SessionIdentity
    from voice_platform.tools.catalog import PLATFORM_TOOLS
    from voice_platform.tools.gateway import ToolGateway
    from voice_platform.tools.registry import ToolRegistry

    await rate_limit(limiter, f"answers:{ctx.organization_id}", limit=120, window_seconds=3600)
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            await check_allowance(s, ctx.organization_id, Limits.from_settings(settings))
        except CallSetupError as exc:
            raise AppError(exc.status, exc.code, exc.message) from None
        agent = await s.scalar(
            select(Agent).where(Agent.id == body.agent_id, Agent.status == "active")
        )
        if agent is None:
            raise AppError(404, "not_found", "Agent not found.")
        draft = await s.get(AgentConfiguration, agent.id)
        assert draft is not None
        config = AgentConfig.model_validate(draft.config)
    kb_ids = []
    for raw in config.knowledge_base_ids:
        try:
            kb_ids.append(uuid.UUID(raw))
        except ValueError:
            continue
    if not kb_ids:
        raise AppError(409, "no_knowledge", "Add a knowledge base to this agent first.")
    lookup = CallKnowledge(retriever, ctx.organization_id, kb_ids)
    found: list[Any] = []

    class _Recording:
        async def lookup(self, question: str) -> Any:
            snippets = await lookup.lookup(question)
            found.extend(snippets)
            return snippets

    class _NoAudit:
        async def record(self, record: Any) -> None:
            return None

    registry = ToolRegistry(PLATFORM_TOOLS)
    session = CallSession(
        SessionIdentity(ctx.organization_id, agent.id, agent.id, agent.name, "knowledge-test"),
        config,
        request.app.state.llm_provider,
        registry,
        ToolGateway(registry, _NoAudit()),
        services={"knowledge": _Recording()},
    )
    session.greeting()
    result = await session.handle_user_turn(body.question)
    spending: Spending = request.app.state.spending
    await spending.add(ctx.organization_id, "answer_test", thought=session.usage_by_tier)
    used = [
        SearchHitOut(
            document_id=uuid.UUID(int=0),
            document_title=s.source,
            heading=s.heading,
            text=s.text,
            similarity=s.similarity,
            keyword_match=False,
        )
        for s in found
    ]
    return TestOut(answer=result.say, used=used)
