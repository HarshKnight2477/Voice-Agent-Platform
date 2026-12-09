"""What one business may use: calls at once, and minutes and spending per month. And how many
calls the whole platform takes at once.

The platform's defaults come from the settings; `organization_limits` holds exceptions.
- Calls at once: counted from `open_calls` under a lock per business, so calls arriving
  together can't slip past the limit. Over it, a new caller hears that the lines are busy.
- Month (the business's own calendar month): once used up, new outgoing calls, test calls and
  agent test runs are refused. Incoming calls are still answered, and no call is ever cut off.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from voice_platform.calls.models import Call, OpenCall
from voice_platform.connections.models import PlatformSettings
from voice_platform.shared.config import Settings
from voice_platform.tenancy.models import Organization
from voice_platform.usage.models import OrganizationLimits, OtherCost

# A call that was asked for but not picked up by a worker holds its line this long.
RESERVED_FOR = timedelta(seconds=60)


@dataclass(frozen=True)
class Limits:
    calls_at_once: int = 10
    monthly_minutes: int = 0  # 0 = no limit
    monthly_budget_usd: Decimal = Decimal(0)  # 0 = no limit
    calls_at_once_total: int = 0  # over all businesses; 0 = no limit

    @classmethod
    def from_settings(cls, s: Settings) -> Limits:
        return cls(
            s.calls_at_once_per_business,
            s.monthly_minutes_per_business,
            Decimal(str(s.monthly_budget_usd_per_business)),
            s.calls_at_once_total,
        )


async def limits_for(s: AsyncSession, org_id: uuid.UUID, defaults: Limits) -> Limits:
    own = await s.get(OrganizationLimits, org_id)
    if own is None:
        return defaults

    def pick[T](value: T | None, default: T) -> T:
        return default if value is None else value

    return Limits(
        pick(own.calls_at_once, defaults.calls_at_once),
        pick(own.monthly_minutes, defaults.monthly_minutes),
        pick(own.monthly_budget_usd, defaults.monthly_budget_usd),
        defaults.calls_at_once_total,
    )


# ---------------------------------------------------------------- calls at once


async def lines_in_use(
    s: AsyncSession,
    org_id: uuid.UUID | None,
    *,
    besides: uuid.UUID | None = None,
    reserved: bool = True,
) -> int:
    """Calls going on now, plus (reserved) those about to start. org_id None: of everybody."""
    running = OpenCall.running_at.is_not(None)
    stmt = select(func.count()).where(
        or_(running, OpenCall.created_at > datetime.now(UTC) - RESERVED_FOR)
        if reserved
        else running,
    )
    if org_id is not None:
        stmt = stmt.where(OpenCall.organization_id == org_id)
    if besides is not None:
        stmt = stmt.where(OpenCall.call_id != besides)
    return int(await s.scalar(stmt) or 0)


async def line_free(
    s: AsyncSession,
    org_id: uuid.UUID,
    limits: Limits,
    *,
    besides: uuid.UUID | None = None,
    reserved: bool = True,
) -> bool:
    """Is there a line for one more call, for this business and on the platform? Holds a lock
    until the transaction ends: add the call to open_calls (or mark it running) in the same
    transaction."""
    await _lock(s, f"lines:{org_id}")
    used = await lines_in_use(s, org_id, besides=besides, reserved=reserved)
    if used >= limits.calls_at_once:
        return False
    total = await s.scalar(select(PlatformSettings.calls_at_once))
    total = limits.calls_at_once_total if total is None else total
    if not total:
        return True
    await _lock(s, "lines")  # always after the business's own lock
    return await lines_in_use(s, None, besides=besides, reserved=reserved) < total


async def _lock(s: AsyncSession, name: str) -> None:
    await s.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": name})


# ---------------------------------------------------------------- the month


@dataclass(frozen=True)
class MonthUsage:
    month_start: datetime
    next_month: datetime
    timezone: str
    minutes: float
    cost_usd: Decimal
    limits: Limits

    @property
    def used(self) -> float | None:
        """Share of the month's allowance used, whichever limit is closest. None: no limit."""
        shares = []
        if self.limits.monthly_minutes:
            shares.append(self.minutes / self.limits.monthly_minutes)
        if self.limits.monthly_budget_usd:
            shares.append(float(self.cost_usd / self.limits.monthly_budget_usd))
        return max(shares, default=None)

    @property
    def used_up(self) -> bool:
        return self.used is not None and self.used >= 1


def month_bounds(now: datetime, timezone: str) -> tuple[datetime, datetime]:
    """The business's calendar month around `now`, with its time zone attached."""
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    local = now.astimezone(zone)
    start = datetime(local.year, local.month, 1, tzinfo=zone)
    end = datetime(local.year + local.month // 12, local.month % 12 + 1, 1, tzinfo=zone)
    return start, end


async def month_usage(
    s: AsyncSession, org_id: uuid.UUID, defaults: Limits, *, now: datetime | None = None
) -> MonthUsage:
    """Every call counts, test calls too: they cost the same. A call still going counts its
    minutes so far; its cost is added when it ends. Agent tests and samples cost money too."""
    now = now or datetime.now(UTC)
    timezone = await s.scalar(select(Organization.timezone).where(Organization.id == org_id))
    start, end = month_bounds(now, timezone or "UTC")
    seconds = func.extract("epoch", func.coalesce(Call.ended_at, now) - Call.started_at)
    row = (
        await s.execute(
            select(
                func.coalesce(func.sum(seconds), 0), func.coalesce(func.sum(Call.cost_usd), 0)
            ).where(Call.organization_id == org_id, Call.created_at >= start, Call.created_at < end)
        )
    ).one()
    other = await s.scalar(
        select(func.coalesce(func.sum(OtherCost.cost_usd), 0)).where(
            OtherCost.organization_id == org_id,
            OtherCost.created_at >= start,
            OtherCost.created_at < end,
        )
    )
    return MonthUsage(
        start,
        end,
        str(start.tzinfo),
        float(row[0]) / 60,
        Decimal(row[1] or 0) + Decimal(other or 0),
        await limits_for(s, org_id, defaults),
    )
