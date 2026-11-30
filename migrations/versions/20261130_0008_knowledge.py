"""Knowledge bases, documents, chunks (pgvector + full-text) and the processing queue.

Revision ID: 0008_knowledge
Revises: 0007_outbound_recordings
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql as pg

revision: str = "0008_knowledge"
down_revision: str | None = "0007_outbound_recordings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "voice_app"
TENANT_TABLES = ("knowledge_bases", "knowledge_documents", "knowledge_chunks")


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


def _org_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id"],
        ["organizations.id"],
        name=f"fk_{table}_organization_id_organizations",
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.create_table(
        "knowledge_bases",
        _id(),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.String(500), server_default="", nullable=False),
        _ts("deleted_at", nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_bases"),
        _org_fk("knowledge_bases"),
    )
    op.create_index(
        "ix_knowledge_bases_org_created", "knowledge_bases", ["organization_id", "created_at"]
    )

    op.create_table(
        "knowledge_documents",
        _id(),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("knowledge_base_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("source_type", sa.String(16), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("filename", sa.String(255), nullable=True),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("source_url", sa.String(2048), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("error", sa.String(300), nullable=True),
        sa.Column("chunk_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("flagged_chunks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("embedding_model", sa.String(100), nullable=True),
        _ts("indexed_at", nullable=True),
        sa.Column("created_by_user_id", pg.UUID(as_uuid=True), nullable=True),
        _ts("deleted_at", nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_documents"),
        _org_fk("knowledge_documents"),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id"],
            ["knowledge_bases.id"],
            name="fk_knowledge_documents_knowledge_base_id_knowledge_bases",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_knowledge_documents_created_by_user_id_users",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "source_type IN ('upload', 'url', 'text')",
            name="ck_knowledge_documents_source_type_values",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'indexed', 'failed')",
            name="ck_knowledge_documents_status_values",
        ),
    )
    op.create_index(
        "ix_knowledge_documents_kb_created",
        "knowledge_documents",
        ["knowledge_base_id", "created_at"],
    )

    op.create_table(
        "knowledge_chunks",
        _id(),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("knowledge_base_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("heading", sa.String(300), server_default="", nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("flagged", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("embedding", Vector(1024), nullable=True),
        sa.Column("embedding_model", sa.String(100), nullable=True),
        sa.Column(
            "search",
            pg.TSVECTOR(),
            sa.Computed(
                "to_tsvector('simple', coalesce(heading, '') || ' ' || text)", persisted=True
            ),
            nullable=True,
        ),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_chunks"),
        _org_fk("knowledge_chunks"),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id"],
            ["knowledge_bases.id"],
            name="fk_knowledge_chunks_knowledge_base_id_knowledge_bases",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["knowledge_documents.id"],
            name="fk_knowledge_chunks_document_id_knowledge_documents",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "document_id", "ordinal", name="uq_knowledge_chunks_document_id_ordinal"
        ),
    )
    op.create_index("ix_knowledge_chunks_kb", "knowledge_chunks", ["knowledge_base_id"])
    op.create_index(
        "ix_knowledge_chunks_search", "knowledge_chunks", ["search"], postgresql_using="gin"
    )
    op.create_index(
        "ix_knowledge_chunks_embedding",
        "knowledge_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    # Ids-only processing queue, readable by the worker across organizations.
    op.create_table(
        "knowledge_jobs",
        _id(),
        sa.Column("organization_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        _ts("run_after"),
        _ts("locked_at", nullable=True),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_jobs"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')",
            name="ck_knowledge_jobs_status_values",
        ),
    )
    op.create_index("ix_knowledge_jobs_queue", "knowledge_jobs", ["status", "run_after"])

    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant ON {table} FOR ALL "
            "USING (organization_id = app_current_org()) "
            "WITH CHECK (organization_id = app_current_org())"
        )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ON knowledge_bases, knowledge_documents TO {APP_ROLE}"
    )
    # Chunks are replaced wholesale when a document is re-indexed or removed.
    op.execute(f"GRANT SELECT, INSERT, DELETE ON knowledge_chunks TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON knowledge_jobs TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("knowledge_jobs")
    op.drop_table("knowledge_chunks")
    op.drop_table("knowledge_documents")
    op.drop_table("knowledge_bases")
