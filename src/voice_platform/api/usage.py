"""/api/v1/usage/current: this month's use against the business's limits."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel, Field

from voice_platform.api.dependencies import AppSettings, AuthContext, SessionMaker, require
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.tenancy.permissions import Permission
from voice_platform.usage.limits import Limits, lines_in_use, month_usage

router = APIRouter(prefix="/api/v1/usage", tags=["usage"])


class CurrentUsage(BaseModel):
    month_start: datetime
    resets_at: datetime
    timezone: str
    minutes_used: float
    minutes_limit: int | None = Field(description="None when there is no limit")
    allowance_used: float | None = Field(
        description="Share of the month's allowance used (1 = all of it). None: no limit."
    )
    allowance_used_up: bool = Field(
        description="New outgoing calls, test calls and test runs are refused until resets_at. "
        "Incoming calls are still answered."
    )
    calls_now: int
    calls_at_once: int = Field(description="Calls this business can have at the same time")


@router.get("/current")
async def current_usage(
    sm: SessionMaker, settings: AppSettings, ctx: AuthContext = require(Permission.ANALYTICS_READ)
) -> CurrentUsage:
    async with tenant_transaction(sm, org_id=ctx.organization_id, user_id=ctx.user_id) as s:
        usage = await month_usage(s, ctx.organization_id, Limits.from_settings(settings))
        now = await lines_in_use(s, ctx.organization_id, reserved=False)
    return CurrentUsage(
        month_start=usage.month_start,
        resets_at=usage.next_month,
        timezone=usage.timezone,
        minutes_used=round(usage.minutes, 1),
        minutes_limit=usage.limits.monthly_minutes or None,
        allowance_used=None if usage.used is None else round(usage.used, 2),
        allowance_used_up=usage.used_up,
        calls_now=now,
        calls_at_once=usage.limits.calls_at_once,
    )
