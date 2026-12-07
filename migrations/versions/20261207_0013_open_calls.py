"""Open calls: an ids-only list, so calls whose worker died can be found and closed.

Revision ID: 0013_open_calls
Revises: 0012_agent_tests
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0013_open_calls"
down_revision: str | None = "0012_agent_tests"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def upgrade() -> None:
    op.create_table(
        "open_calls",
        sa.Column("call_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("call_id", name="pk_open_calls"),
    )
    op.execute(f"GRANT SELECT, INSERT, DELETE ON open_calls TO {APP_ROLE}")
    # Calls already left open. Row-level security is forced, so lift it for this one read.
    op.execute("ALTER TABLE calls NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "INSERT INTO open_calls (call_id, organization_id, created_at) "
        "SELECT id, organization_id, created_at FROM calls "
        "WHERE status IN ('created', 'in_progress')"
    )
    op.execute("ALTER TABLE calls FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("open_calls")
