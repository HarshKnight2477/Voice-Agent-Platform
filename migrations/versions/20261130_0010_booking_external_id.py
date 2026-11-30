"""Bookings remember the matching event in a connected calendar.

Revision ID: 0010_booking_external_id
Revises: 0009_integrations
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_booking_external_id"
down_revision: str | None = "0009_integrations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("external_id", sa.String(255), nullable=True))
    op.add_column("bookings", sa.Column("external_provider", sa.String(40), nullable=True))


def downgrade() -> None:
    op.drop_column("bookings", "external_provider")
    op.drop_column("bookings", "external_id")
