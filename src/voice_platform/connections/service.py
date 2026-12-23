"""Which online services the platform uses right now, and who may sign up.

Voice workers read this at the start of every call, so a change counts from the next call on.
The API asks again every few seconds (LiveServices).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.connections.catalog import JOBS, VENDORS_BY_ID, Job
from voice_platform.connections.models import (
    PlatformEvent,
    PlatformSettings,
    ServiceChoice,
    ServiceConnection,
)
from voice_platform.connections.online import OnlineService, Trouble
from voice_platform.shared.config import Settings
from voice_platform.shared.crypto import SecretBox, SecretBoxError
from voice_platform.shared.logging import get_logger

log = get_logger(__name__)

Sessions = async_sessionmaker[AsyncSession]
Report = Callable[[str, Trouble], None]

RECENT_TROUBLE = timedelta(hours=1)


class NotConnectedError(Exception):
    """Nothing does this job: no service connected, and the server has none of its own."""


@dataclass(frozen=True)
class Services:
    """The connected service per job. None: what the server's own settings say."""

    listen: OnlineService | None = None
    speak: OnlineService | None = None
    think: OnlineService | None = None
    search: OnlineService | None = None

    def missing(self, settings: Settings) -> list[Job]:
        """Jobs nothing does yet. Calls need the first three."""
        own = {
            "listen": settings.speech_provider,
            "speak": settings.speech_provider,
            "think": settings.llm_provider,
            "search": settings.embedding_provider,
        }
        return [job for job in JOBS if getattr(self, job) is None and own[job] == "none"]

    def can_call(self, settings: Settings) -> bool:
        return not set(self.missing(settings)) - {"search"}


def online_service(
    settings: Settings,
    box: SecretBox,
    connection: ServiceConnection,
    job: Job,
    model: str,
    options: dict[str, Any],
    report: Report | None = None,
) -> OnlineService:
    vendor = VENDORS_BY_ID[connection.vendor]
    return OnlineService(
        job=job,
        vendor=vendor.id,
        style=vendor.style,
        model=model,
        base_url=connection.base_url or vendor.base_url,
        api_key=SecretStr(box.decrypt(connection.api_key_encrypted)),
        options=options,
        public_only=bool(connection.base_url) and settings.hosted,
        report=report,
    )


async def load_services(sm: Sessions, settings: Settings, report: Report | None = None) -> Services:
    async with sm() as s:
        rows = (
            await s.execute(
                select(ServiceChoice, ServiceConnection).join(
                    ServiceConnection, ServiceConnection.vendor == ServiceChoice.vendor
                )
            )
        ).all()
    if not rows:
        return Services()
    box = SecretBox.from_settings(settings)
    found: dict[str, OnlineService] = {}
    for choice, connection in rows:
        if connection.vendor in VENDORS_BY_ID and choice.job in JOBS:
            found[choice.job] = online_service(
                settings, box, connection, choice.job, choice.model, choice.options, report
            )
    return Services(**found)


class TroubleLog:
    """Saves trouble with a service where the operator sees it. At most one write a minute per
    service: a busy service says no many times a second."""

    def __init__(self, sm: Sessions) -> None:
        self._sm = sm
        self._last: dict[tuple[str, str], float] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def __call__(self, vendor: str, trouble: Trouble) -> None:
        now = time.monotonic()
        if now - self._last.get((vendor, trouble), -60.0) < 60:
            return
        self._last[(vendor, trouble)] = now
        log.error("service.trouble", vendor=vendor, trouble=trouble)
        task = asyncio.ensure_future(self._save(vendor, trouble))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _save(self, vendor: str, trouble: Trouble) -> None:
        try:
            async with self._sm() as s, s.begin():
                await s.execute(
                    update(ServiceConnection)
                    .where(ServiceConnection.vendor == vendor)
                    .values(
                        trouble=trouble,
                        trouble_at=datetime.now(UTC),
                        updated_at=ServiceConnection.updated_at,
                    )
                )
        except Exception as exc:  # never a reason to disturb a call
            log.warning("service.trouble_not_saved", error=type(exc).__name__)

    async def flush(self) -> None:
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=3)


async def recent_troubles(sm: Sessions) -> list[str]:
    """Kinds of email for the operator (see identity/email.py)."""
    async with sm() as s:
        found = await s.scalars(
            select(ServiceConnection.trouble)
            .join(ServiceChoice, ServiceChoice.vendor == ServiceConnection.vendor)
            .where(ServiceConnection.trouble_at > datetime.now(UTC) - RECENT_TROUBLE)
        )
        return sorted({f"service_{t}" for t in found if t})


# -------------------------------------------------------------- the platform's own settings


@dataclass(frozen=True)
class Rules:
    signup: str  # open | listed | closed
    signup_allowed: tuple[str, ...]
    calls_at_once: int  # over all businesses; 0 = no limit


async def platform_rules(s: AsyncSession, settings: Settings) -> Rules:
    row = await s.get(PlatformSettings, 1)
    signup = (row and row.signup) or settings.signup_default
    if signup == "open" and settings.web_proxy_secret and settings.signup != "open":
        # "Open" was chosen for this computer. On the internet it has to be chosen as well.
        signup = "listed"
    return Rules(
        signup,
        tuple(row.signup_allowed) if row else (),
        row.calls_at_once
        if row and row.calls_at_once is not None
        else settings.calls_at_once_total,
    )


def is_operator(settings: Settings, email: str) -> bool:
    """The address belongs to whoever runs the platform. Also check that it is confirmed."""
    return bool(settings.operator_email) and (
        email.strip().lower() == settings.operator_email.strip().lower()
    )


def may_sign_up(rules: Rules, settings: Settings, email: str) -> bool:
    email = email.strip().lower()
    if rules.signup == "open" or is_operator(settings, email):
        return True
    if rules.signup != "listed":
        return False
    return email in rules.signup_allowed or f"@{email.rpartition('@')[2]}" in rules.signup_allowed


def record(s: AsyncSession, actor: str, action: str, **details: Any) -> None:
    s.add(PlatformEvent(actor=actor, action=action, details=details))


async def reread_documents(s: AsyncSession) -> int:
    """Queue every document of every business again, after a change of search model. The queue
    holds ids only, so this needs no access to what the documents say."""
    result = await s.execute(
        text(
            """
            INSERT INTO knowledge_jobs (organization_id, document_id)
            SELECT DISTINCT organization_id, document_id FROM knowledge_jobs j
            WHERE NOT EXISTS (
                SELECT 1 FROM knowledge_jobs w
                WHERE w.document_id = j.document_id AND w.status = 'queued'
            )
            """
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)


# -------------------------------------------------------------- for long-running processes


class Cached[T]:
    """A value made again when the services change. The old one is closed a while later, when
    nobody is using it any more."""

    CLOSE_AFTER = 120.0

    def __init__(self, make: Callable[[Services], T]) -> None:
        self._make = make
        self._for: Services | None = None
        self._value: T | None = None
        self._closing: set[asyncio.Task[None]] = set()

    def get(self, services: Services) -> T:
        if self._value is None or services != self._for:
            if self._value is not None:
                task = asyncio.ensure_future(self._close(self._value))
                self._closing.add(task)
                task.add_done_callback(self._closing.discard)
            self._value, self._for = self._make(services), services
        return self._value

    async def _close(self, value: T) -> None:
        await asyncio.sleep(self.CLOSE_AFTER)
        close: Callable[[], Awaitable[None]] | None = getattr(value, "aclose", None)
        if close is not None:
            await close()


class LiveServices:
    """The services in use, looked up again every few seconds."""

    CHECK_EVERY = 5.0

    def __init__(self, sm: Sessions, settings: Settings) -> None:
        self._sm = sm
        self._settings = settings
        self._report = TroubleLog(sm)
        self._now = Services()
        self._checked: float | None = None
        self._lock = asyncio.Lock()

    def forget(self) -> None:
        """Look again at the next use (after a change made in this process)."""
        self._checked = None

    async def current(self) -> Services:
        async with self._lock:
            if self._checked is None or time.monotonic() - self._checked > self.CHECK_EVERY:
                try:
                    self._now = await load_services(self._sm, self._settings, self._report)
                except SecretBoxError:
                    raise
                except Exception as exc:
                    if self._checked is None:
                        raise
                    # The database is away for a moment: carry on with what was known.
                    log.warning("service.not_refreshed", error=type(exc).__name__)
                self._checked = time.monotonic()
        return self._now
