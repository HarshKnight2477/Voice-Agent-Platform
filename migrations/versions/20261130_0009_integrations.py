"""Integrations (connections), the built-in booking calendar and outbound messages.

Revision ID: 0009_integrations
Revises: 0008_knowledge
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0009_integrations"
down_revision: str | None = "0008_knowledge"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"
TABLES = ("integrations", "bookings", "outbound_messages")


def _id() -> sa.Column[object]:
    return sa.Column(
        "id", pg.UUID(as_uuid=True), server_default=sa.func.gen_random_uuid(), nullable=False
    )


def _ts(name: str, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=None if nullable else sa.func.now(),
    )


def _org(table: str) -> list[object]:
    return [
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=f"fk_{table}_organization_id_organizations",
            ondelete="CASCADE",
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "integrations",
        _id(),
        *_org("integrations"),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("credentials_encrypted", sa.Text(), nullable=True),
        sa.Column("settings", pg.JSONB(), server_default="{}", nullable=False),
        sa.Column("last_error", sa.String(300), nullable=True),
        _ts("last_checked_at", nullable=True),
        _ts("deleted_at", nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_integrations"),
        sa.CheckConstraint(
            "status IN ('active', 'needs_reauth', 'error', 'disabled')",
            name="ck_integrations_status_values",
        ),
    )
    op.create_index(
        "ix_integrations_org_created", "integrations", ["organization_id", "created_at"]
    )

    op.create_table(
        "bookings",
        _id(),
        *_org("bookings"),
        sa.Column("reference", sa.String(12), nullable=False),
        sa.Column("kind", sa.String(16), server_default="reservation", nullable=False),
        sa.Column("status", sa.String(16), server_default="confirmed", nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("party_size", sa.Integer(), server_default="1", nullable=False),
        sa.Column("customer_name", sa.String(100), nullable=False),
        sa.Column("customer_phone", sa.String(25), nullable=True),
        sa.Column("service", sa.String(100), server_default="", nullable=False),
        sa.Column("notes", sa.String(500), server_default="", nullable=False),
        sa.Column("source", sa.String(16), server_default="call", nullable=False),
        sa.Column("call_id", sa.String(64), nullable=True),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        _ts("cancelled_at", nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_bookings"),
        sa.CheckConstraint(
            "status IN ('confirmed', 'cancelled')", name="ck_bookings_status_values"
        ),
        sa.CheckConstraint("ends_at > starts_at", name="ck_bookings_ends_after_start"),
        sa.CheckConstraint("party_size BETWEEN 1 AND 500", name="ck_bookings_party_size_range"),
        sa.UniqueConstraint(
            "organization_id", "reference", name="uq_bookings_organization_id_reference"
        ),
        sa.UniqueConstraint(
            "organization_id", "idempotency_key", name="uq_bookings_organization_id_idempotency_key"
        ),
    )
    op.create_index("ix_bookings_org_starts", "bookings", ["organization_id", "starts_at"])

    op.create_table(
        "outbound_messages",
        _id(),
        *_org("outbound_messages"),
        sa.Column("channel", sa.String(8), nullable=False),
        sa.Column("to_address", sa.String(255), nullable=False),
        sa.Column("body", sa.String(1000), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("status", sa.String(8), server_default="queued", nullable=False),
        sa.Column("provider_message_id", sa.String(100), nullable=True),
        sa.Column("error", sa.String(300), nullable=True),
        sa.Column("call_id", sa.String(64), nullable=True),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_outbound_messages"),
        sa.CheckConstraint(
            "channel IN ('sms', 'email')", name="ck_outbound_messages_channel_values"
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'sent', 'failed')", name="ck_outbound_messages_status_values"
        ),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_outbound_messages_organization_id_idempotency_key",
        ),
    )
    op.create_index(
        "ix_outbound_messages_org_created", "outbound_messages", ["organization_id", "created_at"]
    )

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant ON {table} FOR ALL "
            "USING (organization_id = app_current_org()) "
            "WITH CHECK (organization_id = app_current_org())"
        )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {', '.join(TABLES)} TO {APP_ROLE}")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
