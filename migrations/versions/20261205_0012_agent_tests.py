"""Agent tests: scripted caller scenarios, test runs and their work queue.

Revision ID: 0012_agent_tests
Revises: 0011_call_usage_costs
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0012_agent_tests"
down_revision: str | None = "0011_call_usage_costs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"


def _id() -> sa.Column[object]:
    return sa.Column(
        "id", pg.UUID(as_uuid=True), server_default=sa.func.gen_random_uuid(), nullable=False
    )


def _ts(name: str, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=None if nullable else sa.func.now(),
    )


def _fk(table: str, column: str, target: str, ondelete: str = "CASCADE") -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{target}.id"], name=f"fk_{table}_{column}_{target}", ondelete=ondelete
    )


def _tenant(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant ON {table} FOR ALL "
        "USING (organization_id = app_current_org()) "
        "WITH CHECK (organization_id = app_current_org())"
    )


def upgrade() -> None:
    op.create_table(
        "agent_test_scenarios",
        _id(),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("caller_lines", pg.JSONB(), nullable=False),
        sa.Column("expect", pg.JSONB(), nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_agent_test_scenarios"),
        _fk("agent_test_scenarios", "organization_id", "organizations"),
        _fk("agent_test_scenarios", "agent_id", "agents"),
    )
    op.create_index(
        "ix_agent_test_scenarios_agent", "agent_test_scenarios", ["organization_id", "agent_id"]
    )

    op.create_table(
        "agent_test_runs",
        _id(),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_version_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column("total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("passed", sa.Integer(), server_default="0", nullable=False),
        sa.Column("results", pg.JSONB(), server_default="[]", nullable=False),
        sa.Column("error", sa.String(300), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_by_user_id", pg.UUID(as_uuid=True), nullable=True),
        _ts("created_at"),
        _ts("started_at", nullable=True),
        _ts("finished_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_agent_test_runs"),
        _fk("agent_test_runs", "organization_id", "organizations"),
        _fk("agent_test_runs", "agent_id", "agents"),
        _fk("agent_test_runs", "agent_version_id", "agent_versions"),
        _fk("agent_test_runs", "created_by_user_id", "users", ondelete="SET NULL"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'passed', 'failed', 'error')",
            name="ck_agent_test_runs_status_values",
        ),
    )
    op.create_index(
        "ix_agent_test_runs_agent_created",
        "agent_test_runs",
        ["organization_id", "agent_id", "created_at"],
    )

    # Ids-only queue, readable by the test runner across organizations.
    op.create_table(
        "agent_test_jobs",
        _id(),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        _ts("run_after"),
        _ts("locked_at", nullable=True),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_agent_test_jobs"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')",
            name="ck_agent_test_jobs_status_values",
        ),
    )
    op.create_index("ix_agent_test_jobs_queue", "agent_test_jobs", ["status", "run_after"])

    _tenant("agent_test_scenarios")
    _tenant("agent_test_runs")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON agent_test_scenarios TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON agent_test_runs TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON agent_test_jobs TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("agent_test_jobs")
    op.drop_table("agent_test_runs")
    op.drop_table("agent_test_scenarios")
