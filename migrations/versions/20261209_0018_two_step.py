"""Two-step sign-in: a code from an authenticator app after the password, and backup codes.

Revision ID: 0018_two_step
Revises: 0017_other_costs
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0018_two_step"
down_revision: str | None = "0017_other_costs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def upgrade() -> None:
    # The app's key, encrypted like carrier passwords. "waiting" holds a key until the first
    # code from it is entered.
    op.add_column("users", sa.Column("two_step_key", sa.String(300)))
    op.add_column("users", sa.Column("two_step_waiting_key", sa.String(300)))
    op.add_column("users", sa.Column("two_step_since", sa.DateTime(timezone=True)))
    # The 30-second step of the last code used: a code works once.
    op.add_column("users", sa.Column("two_step_last_step", sa.BigInteger))
    # A session that has the password but not yet the code. It can do nothing but send the code.
    op.add_column(
        "user_sessions",
        sa.Column("needs_code", sa.Boolean, nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "user_sessions",
        sa.Column("code_tries", sa.SmallInteger, nullable=False, server_default="0"),
    )
    op.create_table(
        "user_backup_codes",
        sa.Column(
            "id", pg.UUID(as_uuid=True), server_default=sa.func.gen_random_uuid(), nullable=False
        ),
        sa.Column("user_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_backup_codes"),
        sa.UniqueConstraint("code_hash", name="uq_user_backup_codes_code_hash"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_user_backup_codes_user_id_users", ondelete="CASCADE"
        ),
    )
    op.create_index("ix_user_backup_codes_user_id", "user_backup_codes", ["user_id"])
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_backup_codes TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("user_backup_codes")
    op.drop_column("user_sessions", "code_tries")
    op.drop_column("user_sessions", "needs_code")
    for name in ("two_step_last_step", "two_step_since", "two_step_waiting_key", "two_step_key"):
        op.drop_column("users", name)
