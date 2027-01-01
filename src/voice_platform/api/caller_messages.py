"""/api/v1/messages: what callers asked the agent to pass on to the business."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from voice_platform.api.dependencies import (
    AppSettings,
    AuthContext,
    Meta,
    SessionMaker,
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
from voice_platform.calls.models import Call, CallerMessage
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.tenancy.permissions import Permission

router = APIRouter(prefix="/api/v1", tags=["messages"])

MessageStatus = Literal["new", "done"]


class CallerMessageOut(BaseModel):
    id: uuid.UUID
    call_id: uuid.UUID
    caller_name: str
    callback_number: str
    message: str
    status: MessageStatus
    is_test: bool = Field(description="Left in a test call")
    created_at: datetime


class CallerMessageSummary(BaseModel):
    new: int
    email_works: bool = Field(
        description="False while the platform has no email service, so no alert can be sent"
    )


class CallerMessageUpdate(BaseModel):
    status: MessageStatus


def _out(m: CallerMessage, direction: str) -> CallerMessageOut:
    return CallerMessageOut(
        id=m.id,
        call_id=m.call_id,
        caller_name=m.caller_name,
        callback_number=m.callback_number,
        message=m.message,
        status="done" if m.status == "done" else "new",
        is_test=direction == "test",
        created_at=m.created_at,
    )


@router.get("/messages")
async def list_caller_messages(
    sm: SessionMaker,
    ctx: AuthContext = require(Permission.CALLS_TRANSCRIPT_READ),
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    status: Annotated[MessageStatus | None, Query()] = None,
) -> Page[CallerMessageOut]:
    """Newest first."""
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        stmt = select(CallerMessage, Call.direction).join(Call, Call.id == CallerMessage.call_id)
        if status:
            stmt = stmt.where(CallerMessage.status == status)
        rows = (
            await s.execute(
                apply_keyset(stmt, CallerMessage.created_at, CallerMessage.id, cursor, limit)
            )
        ).all()
    page = rows[:limit]
    last = page[-1][0] if page else None
    return Page(
        data=[_out(m, direction) for m, direction in page],
        next_cursor=encode_cursor(last.created_at, last.id) if last and len(rows) > limit else None,
    )


@router.get("/messages/summary")
async def caller_message_summary(
    sm: SessionMaker,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.CALLS_TRANSCRIPT_READ),
) -> CallerMessageSummary:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        new = await s.scalar(
            select(func.count()).select_from(CallerMessage).where(CallerMessage.status == "new")
        )
    return CallerMessageSummary(new=new or 0, email_works=settings.email_provider == "smtp")


@router.patch("/messages/{message_id}")
async def update_caller_message(
    message_id: uuid.UUID,
    body: CallerMessageUpdate,
    sm: SessionMaker,
    meta: Meta,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> CallerMessageOut:
    """Mark a message as dealt with, or as new again."""
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        m = await s.get(CallerMessage, message_id, with_for_update=True)
        if m is None:
            raise AppError(404, "not_found", "Message not found.")
        direction = await s.scalar(select(Call.direction).where(Call.id == m.call_id))
        m.status = body.status
        s.add(
            AuditLog(
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                action=f"message.{body.status}",
                target_type="caller_message",
                target_id=str(message_id),
                ip_address=meta.ip,
                request_id=meta.request_id,
            )
        )
        return _out(m, direction or "")
