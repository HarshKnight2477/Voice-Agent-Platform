"""Limits per business: calls at once, minutes and spending per month, and who was warned.

Revision ID: 0014_usage_limits
Revises: 0013_open_calls
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0014_usage_limits"
down_revision: str | None = "0013_open_calls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def _org() -> sa.Column[object]:
    return sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False)


def _org_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id"],
        ["organizations.id"],
        name=f"fk_{table}_organization_id_organizations",
        ondelete="CASCADE",
    )


def _now(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _tenant(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant ON {table} FOR ALL "
        "USING (organization_id = app_current_org()) "
        "WITH CHECK (organization_id = app_current_org())"
    )


def upgrade() -> None:
    op.add_column("open_calls", sa.Column("running_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_open_calls_organization_id", "open_calls", ["organization_id"])
    op.execute(f"GRANT UPDATE ON open_calls TO {APP_ROLE}")

    op.create_table(
        "organization_limits",
        _org(),
        sa.Column("calls_at_once", sa.Integer(), nullable=True),
        sa.Column("monthly_minutes", sa.Integer(), nullable=True),
        sa.Column("monthly_budget_usd", sa.Numeric(12, 2), nullable=True),
        _now("updated_at"),
        sa.PrimaryKeyConstraint("organization_id", name="pk_organization_limits"),
        _org_fk("organization_limits"),
        sa.CheckConstraint("calls_at_once >= 1", name="ck_organization_limits_calls_at_once"),
        sa.CheckConstraint("monthly_minutes >= 0", name="ck_organization_limits_monthly_minutes"),
        sa.CheckConstraint("monthly_budget_usd >= 0", name="ck_organization_limits_monthly_budget"),
    )
    _tenant("organization_limits")
    # Read only: the platform's operator sets limits (cli set-limits), never the app.
    op.execute(f"GRANT SELECT ON organization_limits TO {APP_ROLE}")

    op.create_table(
        "usage_alerts",
        _org(),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("percent", sa.Integer(), nullable=False),
        _now("created_at"),
        sa.PrimaryKeyConstraint("organization_id", "month", "percent", name="pk_usage_alerts"),
        _org_fk("usage_alerts"),
    )
    _tenant("usage_alerts")
    op.execute(f"GRANT SELECT, INSERT ON usage_alerts TO {APP_ROLE}")

    # Ids only: businesses with a call that just ended, read across organizations.
    op.create_table(
        "usage_checks",
        _org(),
        _now("created_at"),
        sa.PrimaryKeyConstraint("organization_id", name="pk_usage_checks"),
    )
    op.execute(f"GRANT SELECT, INSERT, DELETE ON usage_checks TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("usage_checks")
    op.drop_table("usage_alerts")
    op.drop_table("organization_limits")
    op.execute(f"REVOKE UPDATE ON open_calls FROM {APP_ROLE}")
    op.drop_index("ix_open_calls_organization_id", table_name="open_calls")
    op.drop_column("open_calls", "running_at")
