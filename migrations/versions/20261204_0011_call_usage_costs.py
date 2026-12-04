"""What each call used and cost, and how quickly the agent answered.

Revision ID: 0011_call_usage_costs
Revises: 0010_booking_external_id
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0011_call_usage_costs"
down_revision: str | None = "0010_booking_external_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def upgrade() -> None:
    op.add_column("calls", sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True))
    op.add_column("calls", sa.Column("cost_complete", sa.Boolean(), nullable=True))
    op.add_column("calls", sa.Column("avg_response_ms", sa.Float(), nullable=True))
    op.add_column("calls", sa.Column("slowest_response_ms", sa.Float(), nullable=True))

    op.create_table(
        "usage_records",
        sa.Column(
            "id", pg.UUID(as_uuid=True), server_default=sa.func.gen_random_uuid(), nullable=False
        ),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("call_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_version_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("quantity", sa.Numeric(18, 4), nullable=False),
        sa.Column("cost_usd", sa.Numeric(14, 8), nullable=True),
        sa.Column("price_book_version", sa.String(40), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_usage_records"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_usage_records_organization_id_organizations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["call_id"], ["calls.id"], name="fk_usage_records_call_id_calls", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"], ["agents.id"], name="fk_usage_records_agent_id_agents", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["agent_version_id"],
            ["agent_versions.id"],
            name="fk_usage_records_agent_version_id_agent_versions",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "call_id",
            "kind",
            "provider",
            "model",
            name="uq_usage_records_call_id_kind_provider_model",
        ),
    )
    op.create_index(
        "ix_usage_records_org_created", "usage_records", ["organization_id", "created_at"]
    )
    op.execute("ALTER TABLE usage_records ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE usage_records FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY usage_records_tenant ON usage_records FOR ALL "
        "USING (organization_id = app_current_org()) "
        "WITH CHECK (organization_id = app_current_org())"
    )
    op.execute(f"GRANT SELECT, INSERT ON usage_records TO {APP_ROLE}")

    # New permission: seeing what calls cost (Owner, Admin).
    op.bulk_insert(
        sa.table("permissions", sa.column("key"), sa.column("description")),
        [{"key": "usage.read", "description": "View what calls cost"}],
    )
    op.bulk_insert(
        sa.table("role_permissions", sa.column("role_key"), sa.column("permission_key")),
        [{"role_key": r, "permission_key": "usage.read"} for r in ("OWNER", "ADMIN")],
    )


def downgrade() -> None:
    op.execute("DELETE FROM role_permissions WHERE permission_key = 'usage.read'")
    op.execute("DELETE FROM permissions WHERE key = 'usage.read'")
    op.drop_table("usage_records")
    for col in ("slowest_response_ms", "avg_response_ms", "cost_complete", "cost_usd"):
        op.drop_column("calls", col)
