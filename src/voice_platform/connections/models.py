"""Platform-wide tables: they belong to whoever runs the platform, not to a business."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from voice_platform.infrastructure.db_base import Base


def _now() -> datetime:
    return datetime.now(UTC)


def _updated_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
        server_default=func.now(),
    )


class ServiceConnection(Base):
    """A key for one online service."""

    __tablename__ = "service_connections"

    vendor: Mapped[str] = mapped_column(String(32), primary_key=True)
    base_url: Mapped[str | None] = mapped_column(String(300))  # only for "custom"
    api_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    key_hint: Mapped[str] = mapped_column(String(8), nullable=False)  # the last characters
    # What went wrong the last time a call used it: key_refused, no_credit or too_busy.
    trouble: Mapped[str | None] = mapped_column(String(32))
    trouble_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = _updated_at()


class ServiceChoice(Base):
    """Which connected service does a job. No row: what the server's own settings say."""

    __tablename__ = "service_choices"
    __table_args__ = (
        CheckConstraint("job IN ('listen', 'speak', 'think', 'search')", name="job_values"),
    )

    job: Mapped[str] = mapped_column(String(16), primary_key=True)
    vendor: Mapped[str] = mapped_column(
        String(32), ForeignKey("service_connections.vendor"), nullable=False
    )
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    # Found by the test (how the model must be asked) or typed in (prices, voices).
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = _updated_at()


class PlatformSettings(Base):
    """One row. NULL: what the server's own settings say."""

    __tablename__ = "platform_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="one_row"),
        CheckConstraint("signup IN ('open', 'listed', 'closed')", name="signup_values"),
        CheckConstraint("calls_at_once >= 0", name="calls_at_once"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    signup: Mapped[str | None] = mapped_column(String(16))
    # Email addresses, or @domains, that may sign up when signup = listed.
    signup_allowed: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    calls_at_once: Mapped[int | None] = mapped_column(Integer)  # 0 = no limit
    updated_at: Mapped[datetime] = _updated_at()


class PlatformEvent(Base):
    """What was changed on the platform's own settings, by whom. Add-only for the app."""

    __tablename__ = "platform_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    actor: Mapped[str] = mapped_column(String(320), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
