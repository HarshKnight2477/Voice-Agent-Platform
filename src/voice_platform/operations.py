"""Tells whoever runs the platform (OPERATOR_EMAIL) about problems nobody would notice until
it is too late: backups that stopped, a disk that is filling up, and online AI services that
refuse the key, are out of credit or can't keep up.

Whether the platform is up at all has to be watched from outside: see docs/deployment.md.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.connections.service import recent_troubles
from voice_platform.identity.email import AccountEmail, EmailSender
from voice_platform.shared.config import Settings
from voice_platform.shared.logging import get_logger

log = get_logger(__name__)

DISK_FULL = 0.85
REMIND_AFTER = 24 * 3600.0


def problems(settings: Settings, *, running_for: float, now: float | None = None) -> list[str]:
    """Kinds of email to send (see identity/email.py)."""
    found = []
    if settings.backup_status_file:
        # Two in a row missed, with time for one to run.
        allowed = settings.backup_every_hours * 2 * 3600.0 + 3600
        try:
            age = (now or time.time()) - float(Path(settings.backup_status_file).read_text("ascii"))
        except (OSError, ValueError):
            age = None  # none yet: a new server gets the same time to make its first
        if (running_for if age is None else age) > allowed:
            found.append("backups_stopped")
    try:
        disk = shutil.disk_usage(settings.knowledge_dir)
    except OSError:  # the folder is made with the first upload
        disk = shutil.disk_usage(".")
    if disk.used / disk.total >= DISK_FULL:
        found.append("disk_nearly_full")
    return found


async def run_watch(
    settings: Settings,
    mailer: EmailSender,
    stop: asyncio.Event,
    sm: async_sessionmaker[AsyncSession] | None = None,
    every_seconds: float = 300.0,
) -> None:
    started = time.monotonic()
    told: dict[str, float] = {}
    while not stop.is_set():
        now = time.monotonic()
        try:
            found = await asyncio.to_thread(problems, settings, running_for=now - started)
            if sm is not None:
                found += await recent_troubles(sm)
        except Exception as exc:
            log.error("operations.watch_failed", error=type(exc).__name__)
            found = list(told)
        told = {kind: at for kind, at in told.items() if kind in found}  # solved: tell again
        for kind in found:
            if kind not in told or now - told[kind] >= REMIND_AFTER:
                told[kind] = now
                log.error("operations.problem", kind=kind)
                await mailer.send(
                    AccountEmail(settings.operator_email, kind, settings.public_app_url)
                )
        try:
            await asyncio.wait_for(stop.wait(), timeout=every_seconds)
        except TimeoutError:
            pass
