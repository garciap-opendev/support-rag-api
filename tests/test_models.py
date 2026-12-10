"""Tests de metadata y DDL PostgreSQL para los modelos ORM Document y Chunk."""

from pgvector.sqlalchemy import Vector
from sqlalchemy import UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

from app.config import settings
from app.models import Chunk, Document


def test_document_define_columnas_esperadas_y_nulabilidad() -> None:
    """Document incluye texto completo y campos de origen (nulos para uploads)."""
    columns = Document.__table__.columns

    expected_nullable = {
        "id": False,
        "client_id": False,
        "filename": False,
        "file_hash": False,
        "content": False,
        "source": False,
        "repo": True,
        "path": True,
        "commit_sha": True,
        "created_at": False,
    }

    for column_name, is_nullable in expected_nullable.items():
        assert column_name in columns, f"Falta la columna '{column_name}' en documents"
        assert columns[column_name].nullable is is_nullable

    assert columns["client_id"].index is True
    assert columns["source"].default is not None
    assert columns["source"].default.arg == "upload"


def test_document_define_indice_unico_parcial_client_hash_e_indice_client_id() -> None:
    """documents define índice único parcial (client_id, file_hash) para uploads e índice en client_id."""
    unique_constraints = [
        constraint
        for constraint in Document.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    ]
    assert all(
        constraint.name != "uq_documents_client_hash" for constraint in unique_constraints
    )

    indexes_by_name = {index.name: index for index in Document.__table__.indexes}
    assert "uq_documents_client_hash" in indexes_by_name
    hash_index = indexes_by_name["uq_documents_client_hash"]
    assert hash_index.unique is True
    assert [col.name for col in hash_index.columns] == ["client_id", "file_hash"]

    ddl = str(CreateIndex(hash_index).compile(dialect=postgresql.dialect()))
    assert "CREATE UNIQUE INDEX uq_documents_client_hash" in ddl
    assert "ON documents (client_id, file_hash)" in ddl
    assert "WHERE source = 'upload'" in ddl

    assert "ix_documents_client_id" in indexes_by_name
    assert [col.name for col in indexes_by_name["ix_documents_client_id"].columns] == [
        "client_id"
    ]


def test_document_define_indice_unico_parcial_por_client_repo_path() -> None:
    """documents define índice único parcial por (client_id, repo, path) ignorando NULLs."""
    indexes_by_name = {index.name: index for index in Document.__table__.indexes}

    assert "uq_documents_client_repo_path" in indexes_by_name
    repo_path_index = indexes_by_name["uq_documents_client_repo_path"]
    assert repo_path_index.unique is True
    assert [col.name for col in repo_path_index.columns] == ["client_id", "repo", "path"]

    ddl = str(CreateIndex(repo_path_index).compile(dialect=postgresql.dialect()))
    assert "CREATE UNIQUE INDEX uq_documents_client_repo_path" in ddl
    assert "ON documents (client_id, repo, path)" in ddl
    assert "WHERE repo IS NOT NULL AND path IS NOT NULL" in ddl


def test_chunk_mantiene_embedding_384_y_define_indice_hnsw() -> None:
    """chunks mantiene Vector(384) y define índice HNSW con vector_cosine_ops."""
    embedding_col = Chunk.__table__.columns["embedding"]
    assert isinstance(embedding_col.type, Vector)
    assert embedding_col.type.dim == settings.embedding_dimension == 384
    assert embedding_col.nullable is False

    indexes_by_name = {index.name: index for index in Chunk.__table__.indexes}
    assert "ix_chunks_embedding_hnsw" in indexes_by_name

    hnsw_index = indexes_by_name["ix_chunks_embedding_hnsw"]
    assert [col.name for col in hnsw_index.columns] == ["embedding"]
    assert hnsw_index.dialect_options["postgresql"]["using"] == "hnsw"
    assert hnsw_index.dialect_options["postgresql"]["ops"] == {
        "embedding": "vector_cosine_ops"
    }

    ddl = str(CreateIndex(hnsw_index).compile(dialect=postgresql.dialect()))
    assert "CREATE INDEX ix_chunks_embedding_hnsw ON chunks USING hnsw" in ddl
    assert "(embedding vector_cosine_ops)" in ddl
