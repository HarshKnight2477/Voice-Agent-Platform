"""Connections to a business's other systems, and the built-in booking calendar."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from voice_platform.infrastructure.db_base import Base, TimestampMixin, uuid_pk


def _now() -> datetime:
    return datetime.now(UTC)


def _org_fk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )


class Integration(TimestampMixin, Base):
    """One connection from a business to a provider (built-in calendar, SMS, email, their
    own API, Google Calendar, an MCP server). Credentials are encrypted; settings are
    non-secret options. Vendor details never leave the adapter that uses them."""

    __tablename__ = "integrations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'needs_reauth', 'error', 'disabled')", name="status_values"
        ),
        Index("ix_integrations_org_created", "organization_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    credentials_encrypted: Mapped[str | None] = mapped_column(Text)
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    last_error: Mapped[str | None] = mapped_column(String(300))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Booking(TimestampMixin, Base):
    """A reservation or appointment in the built-in calendar."""

    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("status IN ('confirmed', 'cancelled')", name="status_values"),
        CheckConstraint("ends_at > starts_at", name="ends_after_start"),
        CheckConstraint("party_size BETWEEN 1 AND 500", name="party_size_range"),
        UniqueConstraint("organization_id", "reference"),
        UniqueConstraint("organization_id", "idempotency_key"),
        Index("ix_bookings_org_starts", "organization_id", "starts_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    reference: Mapped[str] = mapped_column(String(12), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="reservation")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="confirmed")
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    party_size: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    customer_name: Mapped[str] = mapped_column(String(100), nullable=False)
    customer_phone: Mapped[str | None] = mapped_column(String(25))
    service: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    # Who it's with (a doctor, a stylist), if the business books with named people.
    staff: Mapped[str] = mapped_column(String(80), nullable=False, server_default="")
    notes: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="call")
    call_id: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The matching event in a connected calendar (e.g. Google Calendar), if any.
    external_id: Mapped[str | None] = mapped_column(String(255))
    external_provider: Mapped[str | None] = mapped_column(String(40))


class OutboundMessage(Base):
    """A confirmation or notification sent (or attempted) to a customer: SMS or email."""

    __tablename__ = "outbound_messages"
    __table_args__ = (
        CheckConstraint("channel IN ('sms', 'email')", name="channel_values"),
        CheckConstraint("status IN ('queued', 'sent', 'failed')", name="status_values"),
        UniqueConstraint("organization_id", "idempotency_key"),
        Index("ix_outbound_messages_org_created", "organization_id", "created_at"),
    )
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    channel: Mapped[str] = mapped_column(String(8), nullable=False)
    to_address: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(String(1000), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False, server_default="queued")
    provider_message_id: Mapped[str | None] = mapped_column(String(100))
    error: Mapped[str | None] = mapped_column(String(300))
    call_id: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
