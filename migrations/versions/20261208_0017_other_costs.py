"""Spending that isn't a call (agent tests, trying out answers, voice samples), so it counts
towards a business's monthly budget too.

Revision ID: 0017_other_costs
Revises: 0016_online_services
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0017_other_costs"
down_revision: str | None = "0016_online_services"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def upgrade() -> None:
    op.create_table(
        "other_costs",
        sa.Column("id", sa.BigInteger, sa.Identity(), nullable=False),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("what", sa.String(32), nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_other_costs"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_other_costs_organization_id_organizations",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_other_costs_org_created", "other_costs", ["organization_id", "created_at"])
    op.execute("ALTER TABLE other_costs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE other_costs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY other_costs_tenant ON other_costs FOR ALL "
        "USING (organization_id = app_current_org()) "
        "WITH CHECK (organization_id = app_current_org())"
    )
    op.execute(f"GRANT SELECT, INSERT ON other_costs TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("other_costs")
