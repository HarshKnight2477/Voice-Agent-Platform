from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from voice_platform.infrastructure.db_base import Base


def _now() -> datetime:
    return datetime.now(UTC)


def _org_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )


class OrganizationLimits(Base):
    """Limits that differ from the platform's defaults for one business. NULL = the default;
    0 minutes or budget = no limit. The app can only read it (see cli set-limits)."""

    __tablename__ = "organization_limits"
    __table_args__ = (
        CheckConstraint("calls_at_once >= 1", name="calls_at_once"),
        CheckConstraint("monthly_minutes >= 0", name="monthly_minutes"),
        CheckConstraint("monthly_budget_usd >= 0", name="monthly_budget"),
    )

    organization_id: Mapped[uuid.UUID] = _org_pk()
    calls_at_once: Mapped[int | None] = mapped_column(Integer)
    monthly_minutes: Mapped[int | None] = mapped_column(Integer)
    monthly_budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )


class OtherCost(Base):
    """Spending that isn't a call (see usage/spending.py). Counts towards the month's budget."""

    __tablename__ = "other_costs"
    __table_args__ = (Index("ix_other_costs_org_created", "organization_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    what: Mapped[str] = mapped_column(String(32), nullable=False)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)


class UsageAlert(Base):
    """A warning already sent this month, so each one is sent once."""

    __tablename__ = "usage_alerts"

    organization_id: Mapped[uuid.UUID] = _org_pk()
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    percent: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )


class UsageCheck(Base):
    """Businesses whose usage just changed. Ids only, read across organizations by
    usage/alerts.py, which then works inside each business's own context."""

    __tablename__ = "usage_checks"

    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
