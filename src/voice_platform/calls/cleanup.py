"""Closes calls that nobody is running any more.

The worker closes its own calls. If its process is killed, the machine restarts, or the
database is away when the call ends, the call would show as "still going" forever. Once a
minute this job looks at calls that are still open and asks the media server which rooms
exist: a call without a room is over. A call with a room is left alone, whatever the
database says. If the media server can't be asked, only calls older than any call can last
are closed.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.calls.models import Call, CallMessage, OpenCall
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.shared.logging import get_logger
from voice_platform.telephony.ports import TelephonyProvider

log = get_logger(__name__)

# Long enough for the worker to save the end of a call itself (see recorder.close).
GRACE = timedelta(minutes=3)
# A test call's join link can be used for a while after it is made (token lifetime <= 60 min).
NEVER_JOINED = timedelta(minutes=65)
# Longer than the longest allowed call (agents/config_schema.py: 3600 s) plus the above.
LONGEST = timedelta(hours=3)
BATCH = 500


async def close_lost_calls(
    sm: async_sessionmaker[AsyncSession],
    telephony: TelephonyProvider,
    *,
    now: datetime | None = None,
) -> int:
    """One pass. Returns how many calls were closed."""
    now = now or datetime.now(UTC)
    async with sm() as s:
        open_calls = (
            await s.execute(
                select(OpenCall.call_id, OpenCall.organization_id)
                .where(OpenCall.created_at < now - GRACE)
                .order_by(OpenCall.created_at)
                .limit(BATCH)
            )
        ).all()
    if not open_calls:
        return 0
    rooms: set[str] | None
    try:
        rooms = await telephony.active_rooms()
    except Exception as exc:
        log.warning("cleanup.rooms_unknown", error=type(exc).__name__)
        rooms = None

    closed = 0
    for call_id, org_id in open_calls:
        async with tenant_transaction(sm, org_id=org_id, user_id=None) as s:
            call = await s.get(Call, call_id, with_for_update=True)
            if call is not None and call.status in ("created", "in_progress"):
                if not _is_lost(call, rooms, now):
                    continue
                last_words = await s.scalar(
                    select(func.max(CallMessage.created_at)).where(CallMessage.call_id == call_id)
                )
                call.end_reason = "connection_lost" if call.started_at else "never_connected"
                call.status = "failed"
                # The best known end: the last thing said, not the time of this cleanup.
                call.ended_at = last_words or call.started_at or call.created_at
                closed += 1
                log.warning("cleanup.call_closed", call_id=str(call_id), end_reason=call.end_reason)
            await s.execute(delete(OpenCall).where(OpenCall.call_id == call_id))
    return closed


def _is_lost(call: Call, rooms: set[str] | None, now: datetime) -> bool:
    if rooms is None:
        return now - (call.started_at or call.created_at) > LONGEST
    if call.room_name in rooms:
        return False
    if call.started_at is None:
        # Not joined yet: a test call may still be; a phone call's room exists from the start.
        return now - call.created_at > (NEVER_JOINED if call.channel == "web" else GRACE)
    return now - call.started_at > GRACE


async def run_cleanup(
    sm: async_sessionmaker[AsyncSession],
    telephony: TelephonyProvider,
    stop: asyncio.Event,
    every_seconds: float = 60.0,
) -> None:
    while not stop.is_set():
        try:
            await close_lost_calls(sm, telephony)
        except Exception as exc:  # database briefly unavailable, etc.
            log.error("cleanup.failed", error=type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=every_seconds)
        except TimeoutError:
            pass
