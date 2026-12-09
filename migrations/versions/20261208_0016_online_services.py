"""Online services and platform settings, changed by whoever runs the platform.

Platform-wide: none of these tables belong to a business, so there is no row-level security.
The API only lets the platform's operator reach them.

Revision ID: 0016_online_services
Revises: 0015_retention
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0016_online_services"
down_revision: str | None = "0015_retention"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def _time(name: str) -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "service_connections",
        sa.Column("vendor", sa.String(32), nullable=False),
        sa.Column("base_url", sa.String(300)),
        sa.Column("api_key_encrypted", sa.Text, nullable=False),
        sa.Column("key_hint", sa.String(8), nullable=False),
        sa.Column("trouble", sa.String(32)),
        sa.Column("trouble_at", sa.DateTime(timezone=True)),
        _time("updated_at"),
        sa.PrimaryKeyConstraint("vendor", name="pk_service_connections"),
    )
    op.create_table(
        "service_choices",
        sa.Column("job", sa.String(16), nullable=False),
        sa.Column("vendor", sa.String(32), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("options", pg.JSONB, nullable=False),
        _time("updated_at"),
        sa.PrimaryKeyConstraint("job", name="pk_service_choices"),
        sa.ForeignKeyConstraint(
            ["vendor"],
            ["service_connections.vendor"],
            name="fk_service_choices_vendor_service_connections",
        ),
        sa.CheckConstraint(
            "job IN ('listen', 'speak', 'think', 'search')", name="ck_service_choices_job_values"
        ),
    )
    op.create_table(
        "platform_settings",
        sa.Column("id", sa.Integer, autoincrement=False, nullable=False),
        sa.Column("signup", sa.String(16)),
        sa.Column("signup_allowed", pg.JSONB, nullable=False),
        sa.Column("calls_at_once", sa.Integer),
        _time("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_platform_settings"),
        sa.CheckConstraint("id = 1", name="ck_platform_settings_one_row"),
        sa.CheckConstraint(
            "signup IN ('open', 'listed', 'closed')", name="ck_platform_settings_signup_values"
        ),
        sa.CheckConstraint("calls_at_once >= 0", name="ck_platform_settings_calls_at_once"),
    )
    op.create_table(
        "platform_events",
        sa.Column("id", sa.Integer, sa.Identity(), nullable=False),
        _time("created_at"),
        sa.Column("actor", sa.String(320), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("details", pg.JSONB, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_platform_events"),
    )
    for table in ("service_connections", "service_choices"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON platform_settings TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON platform_events TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("platform_events")
    op.drop_table("platform_settings")
    op.drop_table("service_choices")
    op.drop_table("service_connections")
