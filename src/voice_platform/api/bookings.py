"""/api/v1/bookings, written from the dashboard: walk-ins, moves and blocked time.

The front desk may book outside opening hours, which the agent never does, but not on top of
somebody else. Blocked time is a booking without a customer (source "block"), so the agent
doesn't offer it.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, status
from pydantic import AfterValidator, BaseModel, Field, StringConstraints
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from voice_platform.api.dependencies import AuthContext, Meta, SessionMaker, require
from voice_platform.api.errors import AppError
from voice_platform.api.integrations import BookingOut, booking_out
from voice_platform.audit.models import AuditLog
from voice_platform.identity.service import RequestMeta
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.diary import BLOCK
from voice_platform.integrations.models import Booking, Integration
from voice_platform.integrations.native_calendar import new_reference
from voice_platform.tenancy.permissions import Permission

router = APIRouter(prefix="/api/v1", tags=["bookings"])

_TIMEZONES = frozenset(available_timezones())


def _known(zone: str) -> str:
    if zone not in _TIMEZONES:
        raise ValueError("Unknown time zone.")
    return zone


Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]


class When(BaseModel):
    """As the business's own clock shows it."""

    day: date
    at: time
    minutes: int = Field(ge=5, le=24 * 60)
    timezone: Annotated[str, AfterValidator(_known)]
    staff: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""

    def span(self) -> tuple[datetime, datetime]:
        start = datetime.combine(self.day, self.at.replace(tzinfo=None), ZoneInfo(self.timezone))
        return start, start + timedelta(minutes=self.minutes)


class BookingCreate(When):
    kind: Literal["appointment", "reservation", "block"]
    customer_name: Short = Field(default="", description="For a block: the reason")
    customer_phone: Annotated[
        str, StringConstraints(strip_whitespace=True, pattern=r"^(\+?[0-9 ()-]{5,25})?$")
    ] = ""
    service: Short = ""
    party_size: int = Field(default=1, ge=1, le=500)


async def _check_calendar(s: AsyncSession) -> None:
    google = await s.scalar(
        select(Integration.id).where(
            Integration.provider == "google_calendar",
            Integration.deleted_at.is_(None),
            Integration.status == "active",
        )
    )
    if google is not None:
        raise AppError(
            409,
            "uses_google_calendar",
            "Your bookings live in Google Calendar. Add, move or block time there, and the "
            "agent keeps it free.",
        )


async def _check_free(
    s: AsyncSession,
    org_id: uuid.UUID,
    start: datetime,
    end: datetime,
    staff: str,
    *,
    besides: uuid.UUID | None = None,
) -> None:
    """The same person can't be booked twice. Takes the lock the agent's bookings take."""
    for day in sorted({start.date(), end.date()}):
        await s.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
            {"k": f"booking:{org_id}:{day.isoformat()}"},
        )
    if not staff:
        return
    stmt = select(Booking).where(
        Booking.status == "confirmed",
        Booking.staff == staff,
        Booking.starts_at < end,
        Booking.ends_at > start,
    )
    if besides is not None:
        stmt = stmt.where(Booking.id != besides)
    other = await s.scalar(stmt.limit(1))
    if other is not None:
        at = other.starts_at.astimezone(start.tzinfo).strftime("%H:%M")
        raise AppError(409, "time_taken", f"{staff} already has {other.customer_name} at {at}.")


def _audit(ctx: AuthContext, meta: RequestMeta, action: str, b: Booking) -> AuditLog:
    return AuditLog(
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action=action,
        target_type="booking",
        target_id=str(b.id),
        ip_address=meta.ip,
        request_id=meta.request_id,
        details={"reference": b.reference},
    )


@router.post("/bookings", status_code=status.HTTP_201_CREATED)
async def add_booking(
    body: BookingCreate,
    sm: SessionMaker,
    meta: Meta,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> BookingOut:
    blocked = body.kind == "block"
    if not body.customer_name and not blocked:
        raise AppError(422, "name_missing", "Who is the booking for?")
    start, end = body.span()
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        await _check_calendar(s)
        await _check_free(s, ctx.organization_id, start, end, "" if blocked else body.staff)
        for _ in range(5):
            b = Booking(
                organization_id=ctx.organization_id,
                reference=new_reference(),
                kind="reservation" if body.kind == "reservation" else "appointment",
                starts_at=start,
                ends_at=end,
                party_size=body.party_size,
                customer_name=body.customer_name or "Blocked",
                customer_phone=body.customer_phone or None,
                service=body.service,
                staff=body.staff,
                source=BLOCK if blocked else "dashboard",
                idempotency_key=uuid.uuid4().hex,
            )
            try:
                async with s.begin_nested():
                    s.add(b)
                    await s.flush()
                break
            except IntegrityError:  # reference collision (rare): try another
                continue
        else:
            raise AppError(503, "not_saved", "The booking couldn't be saved. Try again.")
        s.add(_audit(ctx, meta, "booking.added", b))
        await s.refresh(b)
        return booking_out(b)


@router.post("/bookings/{booking_id}/move")
async def move_booking(
    booking_id: uuid.UUID,
    body: When,
    sm: SessionMaker,
    meta: Meta,
    ctx: AuthContext = require(Permission.AGENTS_WRITE),
) -> BookingOut:
    start, end = body.span()
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        b = await s.get(Booking, booking_id, with_for_update=True)
        if b is None or b.status != "confirmed":
            raise AppError(404, "not_found", "Booking not found.")
        if b.external_provider:
            await _check_calendar(s)
        await _check_free(
            s,
            ctx.organization_id,
            start,
            end,
            "" if b.source == BLOCK else body.staff,
            besides=b.id,
        )
        b.starts_at, b.ends_at, b.staff = start, end, body.staff
        s.add(_audit(ctx, meta, "booking.moved", b))
        await s.flush()
        await s.refresh(b)
        return booking_out(b)
