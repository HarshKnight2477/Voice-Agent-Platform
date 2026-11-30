from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from voice_platform.infrastructure.db_base import Base, TimestampMixin, uuid_pk


class Carrier(TimestampMixin, Base):
    """A business's own phone provider connection (SIP trunk): Vobiz, Plivo, Exotel, an
    office phone system, or a softphone account for demos. Bring-your-own-carrier."""

    __tablename__ = "carriers"
    __table_args__ = (Index("ix_carriers_org_created", "organization_id", "created_at"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False, server_default="other")
    # Digest credentials the carrier uses when sending calls to us. Password is encrypted.
    auth_username: Mapped[str | None] = mapped_column(String(100))
    auth_password_encrypted: Mapped[str | None] = mapped_column(Text)
    # Carrier signalling IPs/CIDRs allowed to send calls (alternative or addition to a password).
    allowed_addresses: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    # Outgoing calls: the carrier's SIP address and (if different) the credentials it expects.
    outbound_address: Mapped[str | None] = mapped_column(String(255))
    outbound_username: Mapped[str | None] = mapped_column(String(100))
    outbound_password_encrypted: Mapped[str | None] = mapped_column(Text)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PhoneNumber(TimestampMixin, Base):
    """A business phone number routed to one of its agents. The routing (number -> agent)
    lives here, so reassigning a number never requires changing the media server."""

    __tablename__ = "phone_numbers"
    __table_args__ = (
        CheckConstraint("e164 ~ '^\\+[1-9][0-9]{6,14}$'", name="e164_format"),
        CheckConstraint("status IN ('provisioning', 'active', 'error')", name="status_values"),
        # A number can be connected to only one business at a time.
        Index(
            "uq_phone_numbers_live_e164",
            "e164",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_phone_numbers_org_created", "organization_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    carrier_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("carriers.id", ondelete="RESTRICT"), nullable=False
    )
    e164: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="provisioning")
    livekit_trunk_id: Mapped[str | None] = mapped_column(String(64))
    livekit_dispatch_rule_id: Mapped[str | None] = mapped_column(String(64))
    livekit_outbound_trunk_id: Mapped[str | None] = mapped_column(String(64))
    last_error: Mapped[str | None] = mapped_column(String(300))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def masked(self) -> str:
        return f"{self.e164[:3]}******{self.e164[-4:]}"
