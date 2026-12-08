"""Deletes what callers said and who they are once a business no longer wants it kept
(organizations.data_retention_days).

Deleted: transcripts, timelines, tool records, messages taken, recordings with their files,
texts and emails sent, past bookings, and the caller's phone number on the call. The call
itself stays (time, length, result, usage), so statistics and costs still add up.

Each business is looked at once a day. `retention_checks` is an ids-only list with the time of
the last look, so it can be read across organizations and several API processes never do the
same work; everything else happens inside the business's own context.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.calls.models import (
    Call,
    CallerMessage,
    CallEvent,
    CallMessage,
    CallRecording,
    RetentionCheck,
    ToolExecution,
)
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.integrations.models import Booking, OutboundMessage
from voice_platform.shared.logging import get_logger
from voice_platform.tenancy.models import Organization

log = get_logger(__name__)

EVERY = timedelta(hours=24)
BATCH = 200  # calls per transaction


async def delete_old_data(
    sm: async_sessionmaker[AsyncSession], recordings_dir: str, *, now: datetime | None = None
) -> int:
    """Every business that is due. Returns how many calls were cleared."""
    now = now or datetime.now(UTC)
    cleared = 0
    recordings = await asyncio.to_thread(Path(recordings_dir).resolve)
    while (org_id := await _next(sm, now)) is not None:
        try:
            cleared += await _clear(sm, org_id, recordings, now)
        except Exception as exc:  # one business's problem must not stop the others
            log.error("retention.failed", organization_id=str(org_id), error=type(exc).__name__)
    return cleared


async def _next(sm: async_sessionmaker[AsyncSession], now: datetime) -> uuid.UUID | None:
    """Take the next business that is due, so no other process does."""
    async with sm() as s, s.begin():
        due = (
            select(RetentionCheck.organization_id)
            .where(
                or_(RetentionCheck.checked_at.is_(None), RetentionCheck.checked_at < now - EVERY)
            )
            .order_by(RetentionCheck.checked_at.nulls_first())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        org_id = await s.scalar(due)
        if org_id is not None:
            await s.execute(
                update(RetentionCheck)
                .where(RetentionCheck.organization_id == org_id)
                .values(checked_at=now)
            )
        return org_id


async def _clear(
    sm: async_sessionmaker[AsyncSession], org_id: uuid.UUID, recordings: Path, now: datetime
) -> int:
    total = 0
    while True:
        async with tenant_transaction(sm, org_id=org_id, user_id=None) as s:
            days = await s.scalar(
                select(Organization.data_retention_days).where(Organization.id == org_id)
            )
            if days is None:
                return total
            before = now - timedelta(days=days)
            calls = list(
                await s.scalars(
                    select(Call.id)
                    .where(
                        Call.organization_id == org_id,
                        Call.details_deleted_at.is_(None),
                        func.coalesce(Call.ended_at, Call.created_at) < before,
                        Call.status.not_in(("created", "in_progress")),
                    )
                    .order_by(Call.created_at)
                    .limit(BATCH)
                )
            )
            if total == 0:
                await s.execute(delete(OutboundMessage).where(OutboundMessage.created_at < before))
                await s.execute(delete(Booking).where(Booking.ends_at < before))
            if not calls:
                return total
            keys = await s.scalars(
                select(CallRecording.storage_key).where(CallRecording.call_id.in_(calls))
            )
            # Files before rows: if this stops halfway, the rows are still there to try again.
            for key in keys:
                path = (recordings / key).resolve()
                if recordings in path.parents:
                    await asyncio.to_thread(path.unlink, missing_ok=True)
            for table in (CallMessage, CallEvent, ToolExecution, CallerMessage, CallRecording):
                await s.execute(delete(table).where(table.call_id.in_(calls)))
            outbound = Call.direction == "outbound"
            await s.execute(
                update(Call)
                .where(Call.id.in_(calls))
                .values(
                    from_number=case((outbound, Call.from_number)),
                    to_number=case((~outbound, Call.to_number)),
                    details_deleted_at=now,
                )
            )
        total += len(calls)
        log.info("retention.cleared", organization_id=str(org_id), calls=len(calls))


async def run_retention(
    sm: async_sessionmaker[AsyncSession],
    recordings_dir: str,
    stop: asyncio.Event,
    every_seconds: float = 3600.0,
) -> None:
    while not stop.is_set():
        try:
            await delete_old_data(sm, recordings_dir)
        except Exception as exc:  # database briefly unavailable, etc.
            log.error("retention.failed", error=type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=every_seconds)
        except TimeoutError:
            pass
