"""Alerts about calls that need somebody, and whether a business wants them by email.

Revision ID: 0020_call_alerts
Revises: 0019_booking_staff
Create Date: 2027-01-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0020_call_alerts"
down_revision: str | None = "0019_booking_staff"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("alert_emails", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    # Ids only: calls somebody has to hear about, read across organizations.
    op.create_table(
        "call_alerts",
        sa.Column("call_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("call_id", "kind", name="pk_call_alerts"),
    )
    op.execute(f"GRANT SELECT, INSERT, DELETE ON call_alerts TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("call_alerts")
    op.drop_column("organizations", "alert_emails")
