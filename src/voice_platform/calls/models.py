from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from voice_platform.infrastructure.db_base import Base, uuid_pk


def _now() -> datetime:
    return datetime.now(UTC)


def _org_fk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )


def _call_fk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), ForeignKey("calls.id", ondelete="CASCADE"), nullable=False
    )


class Call(Base):
    """One conversation with the agent: a phone call or a browser test call."""

    __tablename__ = "calls"
    __table_args__ = (
        CheckConstraint("direction IN ('inbound', 'outbound', 'test')", name="direction_values"),
        CheckConstraint("channel IN ('phone', 'web')", name="channel_values"),
        CheckConstraint(
            "status IN ('created', 'in_progress', 'completed', 'transferred', 'failed')",
            name="status_values",
        ),
        Index("ix_calls_org_created", "organization_id", "created_at"),
        Index("ix_calls_org_agent_created", "organization_id", "agent_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    agent_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_versions.id", ondelete="CASCADE"), nullable=False
    )
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="created")
    from_number: Mapped[str | None] = mapped_column(String(32))
    to_number: Mapped[str | None] = mapped_column(String(32))
    room_name: Mapped[str] = mapped_column(String(128), nullable=False)
    phone_number_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("phone_numbers.id", ondelete="SET NULL")
    )
    intent: Mapped[str | None] = mapped_column(String(60))
    outcome: Mapped[str | None] = mapped_column(String(32))
    end_reason: Mapped[str | None] = mapped_column(String(64))
    turns: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Worked out when the call ends (see usage/costing.py). Cost is the providers' cost.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    cost_complete: Mapped[bool | None] = mapped_column(Boolean)
    avg_response_ms: Mapped[float | None] = mapped_column(Float)
    slowest_response_ms: Mapped[float | None] = mapped_column(Float)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What was said and who called has been deleted (calls/retention.py); the rest stays.
    details_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RetentionCheck(Base):
    """When each business's old data was last looked at (calls/retention.py). Ids only, read
    across organizations. A database trigger adds each new business."""

    __tablename__ = "retention_checks"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OpenCall(Base):
    """Calls that may still be going. Ids only, so the cleanup job (calls/cleanup.py) can read
    it across organizations; it looks at each call inside the call's own organization."""

    __tablename__ = "open_calls"

    call_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    # A worker has taken the call: it holds one of the business's lines (usage/limits.py).
    running_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CallMessage(Base):
    """The transcript: one row per spoken turn."""

    __tablename__ = "call_messages"
    __table_args__ = (UniqueConstraint("call_id", "seq"),)
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    call_id: Mapped[uuid.UUID] = _call_fk()
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # caller | agent
    text: Mapped[str] = mapped_column(Text, nullable=False)
    latency_ms: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )


class CallEvent(Base):
    """Timeline entries for the call inspector (LLM requests, tools, transfers, limits)."""

    __tablename__ = "call_events"
    __table_args__ = (UniqueConstraint("call_id", "seq"),)
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    call_id: Mapped[uuid.UUID] = _call_fk()
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )


class ToolExecution(Base):
    """Audit record for every tool request (allowed or refused). Arguments are redacted."""

    __tablename__ = "tool_executions"
    __table_args__ = (Index("ix_tool_executions_call", "call_id"),)
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    call_id: Mapped[uuid.UUID] = _call_fk()
    agent_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    arguments: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CallAlert(Base):
    """Calls somebody has to hear about. Ids only, read across organizations by calls/alerts.py,
    which then works inside each business's own context."""

    __tablename__ = "call_alerts"

    call_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    kind: Mapped[str] = mapped_column(String(24), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )


class CallerMessage(Base):
    """A message the agent took for the business (from the take_message tool)."""

    __tablename__ = "caller_messages"
    __table_args__ = (
        UniqueConstraint("organization_id", "idempotency_key"),
        Index("ix_caller_messages_org_created", "organization_id", "created_at"),
    )
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    call_id: Mapped[uuid.UUID] = _call_fk()
    caller_name: Mapped[str] = mapped_column(String(100), nullable=False)
    callback_number: Mapped[str] = mapped_column(String(25), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="new", server_default="new"
    )
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )


class CallRecording(Base):
    """The audio recording of a call (both sides mixed). Made only when the agent tells the
    caller the call is recorded. The file lives in recording storage under `storage_key`."""

    __tablename__ = "call_recordings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('recording', 'processing', 'ready', 'failed')", name="status_values"
        ),
        UniqueConstraint("call_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    call_id: Mapped[uuid.UUID] = _call_fk()
    egress_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="recording")
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False)
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        server_default=func.now(),
        onupdate=_now,
    )


class UsageRecord(Base):
    """What one call used of one provider's service (minutes, characters, tokens), and its
    cost from the price book in effect when the call happened. One row per call, kind,
    provider and model, so saving the same call twice changes nothing."""

    __tablename__ = "usage_records"
    __table_args__ = (
        UniqueConstraint("call_id", "kind", "provider", "model"),
        Index("ix_usage_records_org_created", "organization_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = _org_fk()
    call_id: Mapped[uuid.UUID] = _call_fk()
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )
    agent_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_versions.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 8))
    price_book_version: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, server_default=func.now()
    )
