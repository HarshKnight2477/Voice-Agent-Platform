"""Carriers (bring-your-own SIP trunks) and phone numbers routed to agents.

Revision ID: 0006_telephony
Revises: 0005_calls
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0006_telephony"
down_revision: str | None = "0005_calls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def _ts(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "carriers",
        sa.Column(
            "id", pg.UUID(as_uuid=True), server_default=sa.func.gen_random_uuid(), nullable=False
        ),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("provider", sa.String(40), server_default="other", nullable=False),
        sa.Column("auth_username", sa.String(100), nullable=True),
        sa.Column("auth_password_encrypted", sa.Text(), nullable=True),
        sa.Column("allowed_addresses", pg.JSONB(), server_default="[]", nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_carriers"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_carriers_organization_id_organizations",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_carriers_org_created", "carriers", ["organization_id", "created_at"])

    op.create_table(
        "phone_numbers",
        sa.Column(
            "id", pg.UUID(as_uuid=True), server_default=sa.func.gen_random_uuid(), nullable=False
        ),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("carrier_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("e164", sa.String(16), nullable=False),
        sa.Column("label", sa.String(100), server_default="", nullable=False),
        sa.Column("agent_id", pg.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(16), server_default="provisioning", nullable=False),
        sa.Column("livekit_trunk_id", sa.String(64), nullable=True),
        sa.Column("livekit_dispatch_rule_id", sa.String(64), nullable=True),
        sa.Column("last_error", sa.String(300), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_phone_numbers"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_phone_numbers_organization_id_organizations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["carrier_id"],
            ["carriers.id"],
            name="fk_phone_numbers_carrier_id_carriers",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agents.id"],
            name="fk_phone_numbers_agent_id_agents",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint("e164 ~ '^\\+[1-9][0-9]{6,14}$'", name="ck_phone_numbers_e164_format"),
        sa.CheckConstraint(
            "status IN ('provisioning', 'active', 'error')", name="ck_phone_numbers_status_values"
        ),
    )
    op.create_index(
        "uq_phone_numbers_live_e164",
        "phone_numbers",
        ["e164"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_phone_numbers_org_created", "phone_numbers", ["organization_id", "created_at"]
    )

    for table in ("carriers", "phone_numbers"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant ON {table} FOR ALL "
            "USING (organization_id = app_current_org()) "
            "WITH CHECK (organization_id = app_current_org())"
        )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON carriers, phone_numbers TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("phone_numbers")
    op.drop_table("carriers")
