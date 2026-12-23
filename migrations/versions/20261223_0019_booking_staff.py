"""Who a booking is with (a doctor, a stylist).

Revision ID: 0019_booking_staff
Revises: 0018_two_step
Create Date: 2026-12-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019_booking_staff"
down_revision: str | None = "0018_two_step"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("staff", sa.String(80), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("bookings", "staff")
