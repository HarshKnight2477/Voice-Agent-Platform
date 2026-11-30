"""Outbound calling settings, number on each call, and call recordings.

Revision ID: 0007_outbound_recordings
Revises: 0006_telephony
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0007_outbound_recordings"
down_revision: str | None = "0006_telephony"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def upgrade() -> None:
    # Where to send outgoing calls, and the credentials the carrier expects for them.
    op.add_column("carriers", sa.Column("outbound_address", sa.String(255), nullable=True))
    op.add_column("carriers", sa.Column("outbound_username", sa.String(100), nullable=True))
    op.add_column("carriers", sa.Column("outbound_password_encrypted", sa.Text(), nullable=True))
    op.add_column(
        "phone_numbers", sa.Column("livekit_outbound_trunk_id", sa.String(64), nullable=True)
    )
    op.add_column("calls", sa.Column("phone_number_id", pg.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_calls_phone_number_id_phone_numbers",
        "calls",
        "phone_numbers",
        ["phone_number_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "call_recordings",
        sa.Column(
            "id", pg.UUID(as_uuid=True), server_default=sa.func.gen_random_uuid(), nullable=False
        ),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("call_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("egress_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), server_default="recording", nullable=False),
        sa.Column("storage_key", sa.String(255), nullable=False),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.String(300), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_call_recordings"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_call_recordings_organization_id_organizations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["call_id"], ["calls.id"], name="fk_call_recordings_call_id_calls", ondelete="CASCADE"
        ),
        sa.CheckConstraint(
            "status IN ('recording', 'processing', 'ready', 'failed')",
            name="ck_call_recordings_status_values",
        ),
        sa.UniqueConstraint("call_id", name="uq_call_recordings_call_id"),
    )
    op.execute("ALTER TABLE call_recordings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE call_recordings FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY call_recordings_tenant ON call_recordings FOR ALL "
        "USING (organization_id = app_current_org()) "
        "WITH CHECK (organization_id = app_current_org())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON call_recordings TO {APP_ROLE}")

    # New permission: placing outgoing calls (Owner, Admin, Manager).
    op.bulk_insert(
        sa.table("permissions", sa.column("key"), sa.column("description")),
        [{"key": "calls.outbound", "description": "Have an agent place outgoing calls"}],
    )
    op.bulk_insert(
        sa.table("role_permissions", sa.column("role_key"), sa.column("permission_key")),
        [
            {"role_key": r, "permission_key": "calls.outbound"}
            for r in ("OWNER", "ADMIN", "MANAGER")
        ],
    )


def downgrade() -> None:
    op.execute("DELETE FROM role_permissions WHERE permission_key = 'calls.outbound'")
    op.execute("DELETE FROM permissions WHERE key = 'calls.outbound'")
    op.drop_table("call_recordings")
    op.drop_constraint("fk_calls_phone_number_id_phone_numbers", "calls", type_="foreignkey")
    op.drop_column("calls", "phone_number_id")
    op.drop_column("phone_numbers", "livekit_outbound_trunk_id")
    for col in ("outbound_password_encrypted", "outbound_username", "outbound_address"):
        op.drop_column("carriers", col)
