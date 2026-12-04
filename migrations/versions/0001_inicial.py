"""Migración inicial: extensión vector y tablas clientes, documents y chunks.

Reproduce exactamente el esquema que creaba `Base.metadata.create_all()` antes de usar
Alembic (mismos nombres de constraints e índices).

Revision ID: 0001
Revises:
Create Date: 2026-12-04

"""
from typing import Sequence, Union

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Dimensión fija a propósito: cambiarla en el futuro es una migración nueva (y reindexar
# los embeddings), no un cambio de EMBEDDING_DIMENSION en el .env.
DIMENSION_EMBEDDING = 384


def upgrade() -> None:
    """Crea la extensión vector y las tablas iniciales."""
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "clientes",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("nombre", sa.String(), nullable=False),
        sa.Column("activo", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("source", sa.String(), server_default="upload", nullable=False),
        sa.Column("repo", sa.String(), nullable=True),
        sa.Column("path", sa.String(), nullable=True),
        sa.Column("commit_sha", sa.String(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["client_id"], ["clientes.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("client_id", "file_hash", name="uq_documents_client_hash"),
    )
    op.create_index("ix_documents_client_id", "documents", ["client_id"], unique=False)
    op.create_index(
        "uq_documents_client_repo_path",
        "documents",
        ["client_id", "repo", "path"],
        unique=True,
        postgresql_where=sa.text("repo IS NOT NULL AND path IS NOT NULL"),
    )

    op.create_table(
        "chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(DIMENSION_EMBEDDING), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_chunks_document_id", "chunks", ["document_id"], unique=False)
    op.create_index(
        "ix_chunks_embedding_hnsw",
        "chunks",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    """Borra las tablas en orden inverso (la extensión vector queda instalada)."""
    op.drop_index("ix_chunks_embedding_hnsw", table_name="chunks")
    op.drop_index("ix_chunks_document_id", table_name="chunks")
    op.drop_table("chunks")
    op.drop_index("uq_documents_client_repo_path", table_name="documents")
    op.drop_index("ix_documents_client_id", table_name="documents")
    op.drop_table("documents")
    op.drop_table("clientes")
