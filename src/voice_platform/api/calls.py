"""/api/v1/agents/{id}/test-calls, /api/v1/calls (history and inspector data),
outgoing calls and call recordings."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, or_, select

from voice_platform.api.dependencies import (
    AppSettings,
    AuthContext,
    Meta,
    SessionMaker,
    calls_possible,
    get_rate_limiter,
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
from voice_platform.calls.models import (
    Call,
    CallEvent,
    CallMessage,
    CallRecording,
    OpenCall,
    ToolExecution,
    UsageRecord,
)
from voice_platform.calls.service import (
    CallSetupError,
    create_outbound_call,
    create_test_call,
    dispatch_metadata,
)
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.runtime.outcome import CallOutcome
from voice_platform.shared.config import Settings
from voice_platform.shared.rate_limit import RateLimiter
from voice_platform.telephony.ports import TelephonyError, TelephonyProvider
from voice_platform.telephony.service import TelephonySetupError, normalize_e164
from voice_platform.tenancy.models import Organization
from voice_platform.tenancy.permissions import Permission
from voice_platform.usage.costing import UNIT
from voice_platform.usage.limits import Limits

CallsPossible = Depends(calls_possible)
router = APIRouter(prefix="/api/v1", tags=["calls"])

Direction = Literal["inbound", "outbound", "test"]
CallStatus = Literal["created", "in_progress", "completed", "transferred", "failed"]


def get_telephony(request: Request) -> TelephonyProvider:
    provider: TelephonyProvider = request.app.state.telephony
    return provider


Telephony = Annotated[TelephonyProvider, Depends(get_telephony)]


class TestCallCreate(BaseModel):
    version_id: uuid.UUID | None = Field(
        default=None, description="Version to test. Defaults to the newest version."
    )


class TestCallOut(BaseModel):
    call_id: uuid.UUID
    agent_version_id: uuid.UUID
    server_url: str
    token: str
    room: str
    expires_at: datetime


class CallSummary(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    agent_version_id: uuid.UUID
    direction: str
    channel: str
    status: str
    from_number: str | None
    to_number: str | None
    intent: str | None
    outcome: str | None = Field(
        description="task_completed, message_taken, transferred, answered or no_conversation"
    )
    end_reason: str | None
    turns: int
    created_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    duration_seconds: float | None
    avg_response_ms: float | None = Field(
        description="Average time from the caller stopping to the agent starting to speak"
    )
    cost_usd: float | None = Field(
        description="What the call cost in provider charges. Only for roles that can view "
        "costs, and only when the platform shows costs to businesses."
    )
    details_deleted_at: datetime | None = Field(
        description="When the conversation, recording and caller's number were deleted, "
        "because the call is older than the business keeps them"
    )


class UsageOut(BaseModel):
    kind: str
    provider: str
    model: str
    quantity: float
    unit: str
    cost_usd: float | None = Field(description="None when hidden or when no price is set")


class TranscriptLine(BaseModel):
    seq: int
    role: str
    text: str
    latency_ms: float | None
    at: datetime


class TimelineEvent(BaseModel):
    seq: int
    type: str
    data: dict[str, Any]
    at: datetime


class ToolAuditOut(BaseModel):
    tool: str
    outcome: str
    error_code: str | None
    latency_ms: float
    attempts: int
    at: datetime


class CallDetail(CallSummary):
    input_tokens: int
    output_tokens: int
    slowest_response_ms: float | None
    cost_complete: bool | None = Field(
        description="False when some usage has no price set, so the cost is a lower bound"
    )
    usage: list[UsageOut]
    transcript: list[TranscriptLine] | None  # None = you lack calls.transcript.read
    timeline: list[TimelineEvent]
    tools: list[ToolAuditOut]


def costs_visible(ctx: AuthContext, settings: Settings) -> bool:
    return bool(settings.show_costs_to_businesses) and Permission.USAGE_READ in ctx.permissions


def _summary(c: Call, *, show_cost: bool = False) -> CallSummary:
    duration = (c.ended_at - c.started_at).total_seconds() if c.ended_at and c.started_at else None
    return CallSummary(
        id=c.id,
        agent_id=c.agent_id,
        agent_version_id=c.agent_version_id,
        direction=c.direction,
        channel=c.channel,
        status=c.status,
        from_number=c.from_number,
        to_number=c.to_number,
        intent=c.intent,
        outcome=c.outcome,
        end_reason=c.end_reason,
        turns=c.turns,
        created_at=c.created_at,
        started_at=c.started_at,
        ended_at=c.ended_at,
        duration_seconds=duration,
        avg_response_ms=c.avg_response_ms,
        cost_usd=float(c.cost_usd) if show_cost and c.cost_usd is not None else None,
        details_deleted_at=c.details_deleted_at,
    )


@router.post(
    "/agents/{agent_id}/test-calls",
    status_code=status.HTTP_201_CREATED,
    dependencies=[CallsPossible],
)
async def start_test_call(
    agent_id: uuid.UUID,
    body: TestCallCreate,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    telephony: Telephony,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> TestCallOut:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        try:
            call, version = await create_test_call(
                s,
                organization_id=ctx.organization_id,
                agent_id=agent_id,
                version_id=body.version_id,
                user_id=ctx.user_id,
                defaults=Limits.from_settings(settings),
            )
        except CallSetupError as exc:
            raise AppError(exc.status, exc.code, exc.message) from None
        s.add(
            AuditLog(
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                action="call.test_started",
                target_type="call",
                target_id=str(call.id),
                ip_address=meta.ip,
                request_id=meta.request_id,
                details={"agent_version": version.number},
            )
        )
    join = telephony.issue_web_join(
        room=call.room_name,
        participant_identity=f"tester-{ctx.user_id.hex[:12]}",
        dispatch_metadata=dispatch_metadata(call),
        ttl=timedelta(minutes=settings.test_call_token_ttl_minutes),
    )
    return TestCallOut(
        call_id=call.id,
        agent_version_id=version.id,
        server_url=join.server_url,
        token=join.token,
        room=join.room,
        expires_at=join.expires_at,
    )


@router.get("/calls")
async def list_calls(
    sm: SessionMaker,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.CALLS_READ),
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    agent_id: Annotated[uuid.UUID | None, Query()] = None,
    direction: Annotated[Direction | None, Query()] = None,
    status_: Annotated[CallStatus | None, Query(alias="status")] = None,
    outcome: Annotated[CallOutcome | None, Query()] = None,
    since: Annotated[datetime | None, Query(description="Calls started at or after this")] = None,
    until: Annotated[datetime | None, Query(description="Calls started before this")] = None,
    number: Annotated[
        str | None,
        Query(min_length=3, max_length=24, description="Part of the caller's or called number"),
    ] = None,
) -> Page[CallSummary]:
    """Newest first. Filters combine (all must match)."""
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        stmt = select(Call)
        if agent_id:
            stmt = stmt.where(Call.agent_id == agent_id)
        if direction:
            stmt = stmt.where(Call.direction == direction)
        if status_:
            stmt = stmt.where(Call.status == status_)
        if outcome:
            stmt = stmt.where(Call.outcome == outcome)
        if since:
            stmt = stmt.where(Call.created_at >= since)
        if until:
            stmt = stmt.where(Call.created_at < until)
        if number:
            digits = "".join(ch for ch in number if ch.isdigit())
            if digits:
                like = f"%{digits}%"
                stmt = stmt.where(or_(Call.from_number.like(like), Call.to_number.like(like)))
        rows = list(await s.scalars(apply_keyset(stmt, Call.created_at, Call.id, cursor, limit)))
    page = rows[:limit]
    return Page(
        data=[_summary(c, show_cost=costs_visible(ctx, settings)) for c in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None,
    )


@router.get("/calls/{call_id}")
async def get_call(
    call_id: uuid.UUID,
    sm: SessionMaker,
    settings: AppSettings,
    ctx: AuthContext = require(Permission.CALLS_READ),
) -> CallDetail:
    can_read_transcript = Permission.CALLS_TRANSCRIPT_READ in ctx.permissions
    show_cost = costs_visible(ctx, settings)
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        call = await s.get(Call, call_id)
        if call is None:
            raise AppError(404, "not_found", "Call not found.")
        messages = (
            list(
                await s.scalars(
                    select(CallMessage)
                    .where(CallMessage.call_id == call_id)
                    .order_by(CallMessage.seq)
                    .limit(2000)
                )
            )
            if can_read_transcript
            else None
        )
        events = list(
            await s.scalars(
                select(CallEvent)
                .where(CallEvent.call_id == call_id)
                .order_by(CallEvent.seq)
                .limit(5000)
            )
        )
        tools = list(
            await s.scalars(
                select(ToolExecution)
                .where(ToolExecution.call_id == call_id)
                .order_by(ToolExecution.at)
                .limit(1000)
            )
        )
        usage = list(
            await s.scalars(
                select(UsageRecord)
                .where(UsageRecord.call_id == call_id)
                .order_by(UsageRecord.kind, UsageRecord.provider, UsageRecord.model)
            )
        )
    base = _summary(call, show_cost=show_cost).model_dump()
    return CallDetail(
        **base,
        input_tokens=call.input_tokens,
        output_tokens=call.output_tokens,
        slowest_response_ms=call.slowest_response_ms,
        cost_complete=call.cost_complete if show_cost else None,
        usage=[
            UsageOut(
                kind=u.kind,
                provider=u.provider,
                model=u.model,
                quantity=float(u.quantity),
                unit=UNIT.get(u.kind, ""),
                cost_usd=float(u.cost_usd) if show_cost and u.cost_usd is not None else None,
            )
            for u in usage
        ],
        transcript=[
            TranscriptLine(
                seq=m.seq, role=m.role, text=m.text, latency_ms=m.latency_ms, at=m.created_at
            )
            for m in messages
        ]
        if messages is not None
        else None,
        timeline=[TimelineEvent(seq=e.seq, type=e.type, data=e.data, at=e.at) for e in events],
        tools=[
            ToolAuditOut(
                tool=t.tool,
                outcome=t.outcome,
                error_code=t.error_code,
                latency_ms=t.latency_ms,
                attempts=t.attempts,
                at=t.at,
            )
            for t in tools
        ],
    )


# ---------------------------------------------------------------- outgoing calls


class OutboundCallCreate(BaseModel):
    phone_number_id: uuid.UUID = Field(description="The business number to call from.")
    to: str = Field(min_length=8, max_length=24, examples=["+919800000000"])
    agent_id: uuid.UUID | None = Field(
        default=None, description="Defaults to the agent the number is routed to."
    )
    consent_confirmed: bool = Field(
        description="You confirm the person agreed to be called by this business (required)."
    )


class OutboundCallOut(BaseModel):
    call_id: uuid.UUID
    status: str


@router.post("/calls/outbound", status_code=status.HTTP_202_ACCEPTED, dependencies=[CallsPossible])
async def start_outbound_call(
    body: OutboundCallCreate,
    sm: SessionMaker,
    meta: Meta,
    telephony: Telephony,
    settings: AppSettings,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    ctx: AuthContext = require(Permission.CALLS_OUTBOUND),
) -> OutboundCallOut:
    """Have an agent call someone. Returns at once; the call's status shows whether it was
    answered (`in_progress` / `completed`) or not (`failed`, with the reason)."""
    if not body.consent_confirmed:
        raise AppError(
            422, "consent_required", "Only call people who agreed to be called by your business."
        )
    try:
        to = normalize_e164(body.to)
    except TelephonySetupError as exc:
        raise AppError(exc.status, exc.code, exc.message) from None
    # Per business, whoever starts them: limits what a taken-over account can run up.
    await rate_limit(
        limiter,
        f"outbound:org:{ctx.organization_id}",
        limit=settings.outbound_calls_per_hour,
        window_seconds=3600,
    )
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        org = await s.get(Organization, ctx.organization_id)
        assert org is not None
        try:
            call = await create_outbound_call(
                s,
                organization_id=ctx.organization_id,
                user_id=ctx.user_id,
                phone_number_id=body.phone_number_id,
                to=to,
                agent_id=body.agent_id,
                now=datetime.now(UTC),
                timezone=org.timezone,
                defaults=Limits.from_settings(settings),
            )
        except CallSetupError as exc:
            raise AppError(exc.status, exc.code, exc.message) from None
        s.add(
            AuditLog(
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                action="call.outbound_started",
                target_type="call",
                target_id=str(call.id),
                ip_address=meta.ip,
                request_id=meta.request_id,
                details={"to": f"{to[:3]}******{to[-4:]}"},
            )
        )
    try:
        await telephony.dispatch_agent(
            room=call.room_name, dispatch_metadata=dispatch_metadata(call)
        )
    except TelephonyError:
        async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
            row = await s.get(Call, call.id, with_for_update=True)
            assert row is not None
            row.status, row.end_reason = "failed", "agent_unavailable"
            await s.execute(delete(OpenCall).where(OpenCall.call_id == call.id))
        raise AppError(
            503, "agent_unavailable", "The agent couldn't be started. Try again."
        ) from None
    return OutboundCallOut(call_id=call.id, status=call.status)


# ---------------------------------------------------------------- recordings


class RecordingOut(BaseModel):
    call_id: uuid.UUID
    status: str  # recording | processing | ready | failed
    duration_seconds: float | None
    size_bytes: int | None
    error: str | None
    audio_url: str | None


async def _recording(
    sm: SessionMaker, ctx: AuthContext, call_id: uuid.UUID, telephony: TelephonyProvider
) -> CallRecording:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        rec = await s.scalar(select(CallRecording).where(CallRecording.call_id == call_id))
        if rec is None:
            raise AppError(404, "not_found", "This call has no recording.")
        if rec.status in ("recording", "processing"):
            # Ask the media server how the file is coming along.
            try:
                info = await telephony.recording_status(rec.egress_id)
            except TelephonyError:
                return rec
            if info.status != rec.status:
                rec.status = info.status
                rec.duration_seconds = info.duration_seconds
                rec.size_bytes = info.size_bytes
                rec.error = info.error
                rec.updated_at = datetime.now(UTC)
                await s.flush()
        return rec


@router.get("/calls/{call_id}/recording")
async def get_recording(
    call_id: uuid.UUID,
    sm: SessionMaker,
    telephony: Telephony,
    ctx: AuthContext = require(Permission.RECORDINGS_READ),
) -> RecordingOut:
    rec = await _recording(sm, ctx, call_id, telephony)
    return RecordingOut(
        call_id=call_id,
        status=rec.status,
        duration_seconds=rec.duration_seconds,
        size_bytes=rec.size_bytes,
        error=rec.error,
        audio_url=f"/api/v1/calls/{call_id}/recording/audio" if rec.status == "ready" else None,
    )


def recording_path(settings_dir: str, storage_key: str) -> Path:
    base = Path(settings_dir).resolve()
    path = (base / storage_key).resolve()
    if base not in path.parents:  # keys are ours, but never serve outside storage
        raise AppError(404, "not_found", "Recording file not found.")
    return path


@router.get("/calls/{call_id}/recording/audio")
async def get_recording_audio(
    call_id: uuid.UUID,
    sm: SessionMaker,
    meta: Meta,
    settings: AppSettings,
    telephony: Telephony,
    download: bool = False,
    ctx: AuthContext = require(Permission.RECORDINGS_READ),
) -> FileResponse:
    if download and Permission.RECORDINGS_DOWNLOAD not in ctx.permissions:
        raise AppError(403, "forbidden", "You can listen to recordings but not download them.")
    rec = await _recording(sm, ctx, call_id, telephony)
    if rec.status != "ready":
        raise AppError(409, "not_ready", "The recording isn't ready yet.")
    path = recording_path(settings.recordings_dir, rec.storage_key)
    if not path.is_file():
        raise AppError(404, "not_found", "Recording file not found.")
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        s.add(
            AuditLog(
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                action="recording.downloaded" if download else "recording.played",
                target_type="call",
                target_id=str(call_id),
                ip_address=meta.ip,
                request_id=meta.request_id,
                details={},
            )
        )
    return FileResponse(
        path,
        media_type="audio/ogg",
        filename=f"call-{call_id}.ogg" if download else None,
        content_disposition_type="attachment" if download else "inline",
        headers={"Cache-Control": "private, no-store"},
    )
