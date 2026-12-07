"""Tells a business's owners and admins when the month's allowance is nearly or fully used.

When a call's cost is saved, its business is put on an ids-only list (`usage_checks`). Once
a minute this job works through the list. Each warning is recorded before it is sent, so it
goes out at most once a month however many API processes are running.
"""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.identity.email import AccountEmail, EmailSender
from voice_platform.identity.models import User
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.shared.logging import get_logger
from voice_platform.tenancy.models import Membership
from voice_platform.tenancy.permissions import Role
from voice_platform.usage.limits import Limits, month_usage
from voice_platform.usage.models import UsageAlert, UsageCheck

log = get_logger(__name__)

WARN_AT = (80, 100)  # percent of the month's allowance
BATCH = 200


async def send_usage_alerts(
    sm: async_sessionmaker[AsyncSession],
    mailer: EmailSender,
    defaults: Limits,
    dashboard_url: str,
) -> int:
    """One pass. Returns how many businesses were warned."""
    async with sm() as s:
        org_ids = list(
            await s.scalars(
                select(UsageCheck.organization_id).order_by(UsageCheck.created_at).limit(BATCH)
            )
        )
    warned = 0
    for org_id in org_ids:
        percent, people = await _check(sm, org_id, defaults)
        if percent is None:
            continue
        warned += 1
        log.warning("usage.allowance", organization_id=str(org_id), percent=percent)
        for address in people:
            await mailer.send(AccountEmail(address, f"usage_{percent}", f"{dashboard_url}/home"))
    return warned


async def _check(
    sm: async_sessionmaker[AsyncSession], org_id: uuid.UUID, defaults: Limits
) -> tuple[int | None, list[str]]:
    """The warning to send now, if any, and to whom."""
    async with tenant_transaction(sm, org_id=org_id, user_id=None) as s:
        # Off the list first: a call that ends while we look puts the business back on it.
        await s.execute(delete(UsageCheck).where(UsageCheck.organization_id == org_id))
        usage = await month_usage(s, org_id, defaults)
        reached = [p for p in WARN_AT if usage.used is not None and usage.used * 100 >= p]
        if not reached:
            return None, []
        month = usage.month_start.date()
        new = list(
            await s.scalars(
                insert(UsageAlert)
                .values(
                    [{"organization_id": org_id, "month": month, "percent": p} for p in reached]
                )
                .on_conflict_do_nothing()
                .returning(UsageAlert.percent)
            )
        )
        if max(reached) not in new:
            return None, []
        people = await s.scalars(
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(
                Membership.organization_id == org_id,
                Membership.role_key.in_((Role.OWNER.value, Role.ADMIN.value)),
                User.is_active,
                User.deleted_at.is_(None),
            )
        )
        return max(reached), list(people)


async def run_usage_alerts(
    sm: async_sessionmaker[AsyncSession],
    mailer: EmailSender,
    defaults: Limits,
    dashboard_url: str,
    stop: asyncio.Event,
    every_seconds: float = 60.0,
) -> None:
    while not stop.is_set():
        try:
            await send_usage_alerts(sm, mailer, defaults, dashboard_url)
        except Exception as exc:  # database briefly unavailable, etc.
            log.error("usage.alerts_failed", error=type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=every_seconds)
        except TimeoutError:
            pass
