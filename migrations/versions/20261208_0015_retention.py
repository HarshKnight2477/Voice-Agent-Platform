"""Delete old call data: the app may delete it, and an ids-only list of businesses to look at.

Revision ID: 0015_retention
Revises: 0014_usage_limits
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0015_retention"
down_revision: str | None = "0014_usage_limits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"
# Still under row-level security: only ever the rows of the business being worked on.
DELETABLE = (
    "call_messages, call_events, tool_executions, caller_messages, call_recordings, "
    "outbound_messages, bookings"
)


def upgrade() -> None:
    op.add_column(
        "calls", sa.Column("details_deleted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute(f"GRANT DELETE ON {DELETABLE} TO {APP_ROLE}")

    op.create_table(
        "retention_checks",
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("organization_id", name="pk_retention_checks"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_retention_checks_organization_id_organizations",
            ondelete="CASCADE",
        ),
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON retention_checks TO {APP_ROLE}")
    # Every business is on the list from the moment it exists, however it is created.
    op.execute(
        """
        CREATE FUNCTION organizations_add_retention_check() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          INSERT INTO retention_checks (organization_id) VALUES (NEW.id);
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER organizations_retention_check AFTER INSERT ON organizations "
        "FOR EACH ROW EXECUTE FUNCTION organizations_add_retention_check()"
    )
    # Businesses that exist already. Row-level security is forced, so lift it for this read.
    op.execute("ALTER TABLE organizations NO FORCE ROW LEVEL SECURITY")
    op.execute("INSERT INTO retention_checks (organization_id) SELECT id FROM organizations")
    op.execute("ALTER TABLE organizations FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DROP TRIGGER organizations_retention_check ON organizations")
    op.execute("DROP FUNCTION organizations_add_retention_check()")
    op.drop_table("retention_checks")
    op.execute(f"REVOKE DELETE ON {DELETABLE} FROM {APP_ROLE}")
    op.drop_column("calls", "details_deleted_at")
