"""Tells a business at once about a call that needs somebody: a message for them, an
emergency, or a transfer nobody answered. Calls that broke go to the platform's operator.

The worker puts the call on an ids-only list (`call_alerts`) together with what happened.
This job takes calls off the list and sends the emails, which say what kind of call it was
and link to it. What the caller said, and who they are, stays behind the sign-in.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.calls.models import CallAlert
from voice_platform.identity.email import AccountEmail, EmailSender
from voice_platform.identity.models import User
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.shared.logging import get_logger
from voice_platform.tenancy.models import Membership, Organization
from voice_platform.tenancy.permissions import Role

log = get_logger(__name__)

MESSAGE, EMERGENCY, TRANSFER_FAILED, CALL_FAILED = (
    "message",
    "emergency",
    "transfer_failed",
    "call_failed",
)
BATCH = 100
TOO_OLD = timedelta(hours=12)  # after an outage: old news isn't an alert
OPERATOR_EVERY = 3600.0  # seconds between emails about failing calls


class CallAlerts:
    def __init__(
        self,
        sm: async_sessionmaker[AsyncSession],
        mailer: EmailSender,
        dashboard_url: str,
        operator_email: str = "",
    ) -> None:
        self._sm, self._mailer = sm, mailer
        self._url, self._operator = dashboard_url.rstrip("/"), operator_email
        self._operator_told: float | None = None

    async def send(self) -> int:
        """One pass. Returns how many emails were sent."""
        async with self._sm() as s, s.begin():
            # Off the list first. Of several API processes, only the one that deletes it sends it.
            due = (
                select(CallAlert.call_id, CallAlert.kind)
                .order_by(CallAlert.created_at)
                .limit(BATCH)
                .cte("due")
            )
            taken = (
                await s.execute(
                    delete(CallAlert)
                    .where(CallAlert.call_id == due.c.call_id, CallAlert.kind == due.c.kind)
                    .returning(
                        CallAlert.call_id,
                        CallAlert.kind,
                        CallAlert.organization_id,
                        CallAlert.created_at,
                    )
                )
            ).all()
        sent = 0
        for call_id, kind, org_id, at in taken:
            if at < datetime.now(UTC) - TOO_OLD:
                continue
            log.warning("call.alert", kind=kind, call_id=str(call_id), organization_id=str(org_id))
            if kind == CALL_FAILED:
                sent += await self._tell_operator()
                continue
            page = "messages" if kind == MESSAGE else f"calls/{call_id}"
            for address in await self._people(org_id):
                await self._mailer.send(
                    AccountEmail(address, f"caller_{kind}", f"{self._url}/{page}")
                )
                sent += 1
        return sent

    async def _tell_operator(self) -> int:
        now = time.monotonic()
        if not self._operator:
            return 0
        if self._operator_told is not None and now - self._operator_told < OPERATOR_EVERY:
            return 0
        self._operator_told = now
        await self._mailer.send(AccountEmail(self._operator, "calls_failing", self._url))
        return 1

    async def _people(self, org_id: uuid.UUID) -> list[str]:
        """Owners and admins, if the business wants these emails."""
        async with tenant_transaction(self._sm, org_id=org_id, user_id=None) as s:
            people = await s.scalars(
                select(User.email)
                .join(Membership, Membership.user_id == User.id)
                .join(Organization, Organization.id == Membership.organization_id)
                .where(
                    Membership.organization_id == org_id,
                    Membership.role_key.in_((Role.OWNER.value, Role.ADMIN.value)),
                    Organization.alert_emails.is_(True),
                    Organization.deleted_at.is_(None),
                    User.is_active,
                    User.deleted_at.is_(None),
                )
            )
            return list(people)


async def run_call_alerts(
    alerts: CallAlerts, stop: asyncio.Event, every_seconds: float = 10.0
) -> None:
    while not stop.is_set():
        try:
            await alerts.send()
        except Exception as exc:  # database briefly unavailable, etc.
            log.error("call.alerts_failed", error=type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=every_seconds)
        except TimeoutError:
            pass
