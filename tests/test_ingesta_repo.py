"""Tests unitarios (sin base) para la ingesta de documentos de repositorios (M2-16)."""

import hashlib
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.sql.dml import Delete

from app.config import settings
from app.models import Chunk, Document
from app.services.ingestion import (
    IngestionError,
    ResultadoIngestaRepo,
    ingest_repo_document,
    normalizar_path_repo,
)
from app.services.md_extractor import InvalidMDError, MDWithoutTextError

MD_V1 = (
    "# Guía de pagos\n\n"
    "Introducción general de pagos.\n\n"
    "## Errores comunes\n\n"
    "Verificar el estado del comprobante.\n"
).encode("utf-8")

MD_V2 = (
    "# Guía de pagos\n\n"
    "Versión actualizada de la guía.\n\n"
    "## Errores comunes\n\n"
    "Consultar en el panel de auditoría.\n\n"
    "## Reintentos\n\n"
    "Los reintentos se ejecutan cada 15 minutos.\n"
).encode("utf-8")

SHA_1 = "1" * 40
SHA_2 = "2" * 40


def _configurar_db_para_insert(db_falsa: MagicMock) -> list[Document]:
    """Captura los `Document` agregados y asigna UUID en `flush`."""
    documentos: list[Document] = []

    def _add(obj: object) -> None:
        if isinstance(obj, Document):
            documentos.append(obj)

    def _flush() -> None:
        for doc in documentos:
            if doc.id is None:
                doc.id = uuid4()

    db_falsa.scalar.return_value = None
    db_falsa.add.side_effect = _add
    db_falsa.flush.side_effect = _flush
    return documentos


def _doc_repo(
    *,
    client_id: str = "omint",
    repo: str = "org/docs",
    path: str = "docs/api/pagos.md",
    commit_sha: str = SHA_1,
    contenido: bytes = MD_V1,
) -> Document:
    return Document(
        id=uuid4(),
        client_id=client_id,
        filename=path.rsplit("/", 1)[-1],
        file_hash=hashlib.sha256(contenido).hexdigest(),
        content=contenido.decode("utf-8"),
        source="github",
        repo=repo,
        path=path,
        commit_sha=commit_sha,
    )


def _deletes(db: MagicMock) -> list[Delete]:
    return [c.args[0] for c in db.execute.call_args_list if isinstance(c.args[0], Delete)]


# --- Normalización y validación de entrada ------------------------------------------------


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("docs/a.md", "docs/a.md"),
        ("./docs/a.md", "docs/a.md"),
        ("././docs/a.md", "docs/a.md"),
        ("/docs/a.md", "docs/a.md"),
        ("///docs/a.md", "docs/a.md"),
        ("/./docs/a.md", "docs/a.md"),
        ("  ./docs/a.md  ", "docs/a.md"),
        ("docs\\api\\pagos.md", "docs/api/pagos.md"),
        (".\\docs\\a.md", "docs/a.md"),
        ("docs//api/./pagos.md", "docs/api/pagos.md"),
        ("README.MD", "README.MD"),
        ("docs/Guia.Md", "docs/Guia.Md"),
        ("docs/v1..v2.md", "docs/v1..v2.md"),
    ],
)
def test_normalizar_path_repo_valido(entrada: str, esperado: str) -> None:
    assert normalizar_path_repo(entrada) == esperado


@pytest.mark.parametrize(
    "path_invalido",
    [
        "",
        "   ",
        "/",
        "///",
        "./",
        ".\\",
        ".",
        "././",
        "docs/a.md/",
        "../a.md",
        "docs/../a.md",
        "./../a.md",
        "docs\\..\\a.md",
        "..",
        "docs/..",
        "docs/manual.pdf",
        "docs/notas.txt",
        "docs/README",
        "docs/.md",
        ".md",
        "imagen.png",
    ],
)
def test_ingest_repo_rechaza_path_o_extension_invalida_sin_tocar_db(
    db_falsa: MagicMock,
    path_invalido: str,
) -> None:
    with pytest.raises(ValueError):
        ingest_repo_document(
            db=db_falsa,
            client_id="omint",
            repo="org/docs",
            path=path_invalido,
            commit_sha=SHA_1,
            file_bytes=MD_V1,
        )

    db_falsa.scalar.assert_not_called()
    db_falsa.add.assert_not_called()
    db_falsa.commit.assert_not_called()


@pytest.mark.parametrize("repo_invalido", ["", "   ", "\t\n"])
def test_ingest_repo_rechaza_repo_vacio_sin_tocar_db(
    db_falsa: MagicMock,
    repo_invalido: str,
) -> None:
    with pytest.raises(ValueError, match="repo"):
        ingest_repo_document(
            db=db_falsa,
            client_id="omint",
            repo=repo_invalido,
            path="docs/a.md",
            commit_sha=SHA_1,
            file_bytes=MD_V1,
        )

    db_falsa.scalar.assert_not_called()
    db_falsa.commit.assert_not_called()


@pytest.mark.parametrize("commit_invalido", ["", "   ", "\n"])
def test_ingest_repo_rechaza_commit_sha_vacio_sin_tocar_db(
    db_falsa: MagicMock,
    commit_invalido: str,
) -> None:
    with pytest.raises(ValueError, match="commit_sha"):
        ingest_repo_document(
            db=db_falsa,
            client_id="omint",
            repo="org/docs",
            path="docs/a.md",
            commit_sha=commit_invalido,
            file_bytes=MD_V1,
        )

    db_falsa.scalar.assert_not_called()
    db_falsa.commit.assert_not_called()


@pytest.mark.parametrize("bytes_vacios", [b"", b"   \n\t  \n"])
def test_ingest_repo_md_sin_texto_lanza_md_without_text_error(
    db_falsa: MagicMock,
    bytes_vacios: bytes,
) -> None:
    db_falsa.scalar.return_value = None

    with pytest.raises(MDWithoutTextError):
        ingest_repo_document(
            db=db_falsa,
            client_id="omint",
            repo="org/docs",
            path="docs/vacio.md",
            commit_sha=SHA_1,
            file_bytes=bytes_vacios,
        )

    db_falsa.add.assert_not_called()
    db_falsa.commit.assert_not_called()


def test_ingest_repo_md_binario_lanza_invalid_md_error(db_falsa: MagicMock) -> None:
    db_falsa.scalar.return_value = None

    with pytest.raises(InvalidMDError):
        ingest_repo_document(
            db=db_falsa,
            client_id="omint",
            repo="org/docs",
            path="docs/binario.md",
            commit_sha=SHA_1,
            file_bytes=b"\x00\x01\x02",
        )

    db_falsa.add.assert_not_called()
    db_falsa.commit.assert_not_called()


# --- Flujos del servicio (creado / sin_cambios / actualizado / errores / carrera) --------


def test_ingest_repo_crea_documento_normalizando_campos(db_falsa: MagicMock) -> None:
    documentos = _configurar_db_para_insert(db_falsa)

    resultado = ingest_repo_document(
        db=db_falsa,
        client_id="omint",
        repo="  org/docs  ",
        path=" .\\docs\\api\\pagos.md ",
        commit_sha=f"  {SHA_1}  ",
        file_bytes=MD_V1,
    )

    assert len(documentos) == 1
    doc = documentos[0]
    assert resultado == ResultadoIngestaRepo(
        document_id=doc.id,
        chunks_count=2,
        accion="creado",
    )
    assert doc.client_id == "omint"
    assert doc.source == "github"
    assert doc.repo == "org/docs"
    assert doc.path == "docs/api/pagos.md"
    assert doc.filename == "pagos.md"
    assert doc.commit_sha == SHA_1
    assert doc.file_hash == hashlib.sha256(MD_V1).hexdigest()
    assert "Guía de pagos" in doc.content

    chunk_rows = db_falsa.add_all.call_args.args[0]
    assert len(chunk_rows) == 2
    assert all(isinstance(c, Chunk) for c in chunk_rows)
    assert all(c.document_id == doc.id for c in chunk_rows)
    assert all(len(c.embedding) == settings.embedding_dimension for c in chunk_rows)
    db_falsa.commit.assert_called_once()
    db_falsa.rollback.assert_not_called()


def test_ingest_repo_mismo_hash_y_mismo_commit_no_reprocesa_ni_commitea(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = _doc_repo(commit_sha=SHA_1, contenido=MD_V1)
    db_falsa.scalar.side_effect = [doc, 2]
    extract_mock = MagicMock()
    monkeypatch.setattr("app.services.ingestion.extract_text_from_md", extract_mock)

    resultado = ingest_repo_document(
        db=db_falsa,
        client_id="omint",
        repo="org/docs",
        path="./docs/api/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )

    assert resultado == ResultadoIngestaRepo(
        document_id=doc.id, chunks_count=2, accion="sin_cambios"
    )
    extract_mock.assert_not_called()
    db_falsa.add.assert_not_called()
    db_falsa.add_all.assert_not_called()
    db_falsa.commit.assert_not_called()


def test_ingest_repo_mismo_hash_y_commit_distinto_actualiza_solo_commit(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = _doc_repo(commit_sha=SHA_1, contenido=MD_V1)
    db_falsa.scalar.side_effect = [doc, 2]
    extract_mock = MagicMock()
    monkeypatch.setattr("app.services.ingestion.extract_text_from_md", extract_mock)

    resultado = ingest_repo_document(
        db=db_falsa,
        client_id="omint",
        repo="org/docs",
        path="docs/api/pagos.md",
        commit_sha=SHA_2,
        file_bytes=MD_V1,
    )

    assert resultado == ResultadoIngestaRepo(
        document_id=doc.id, chunks_count=2, accion="sin_cambios"
    )
    assert doc.commit_sha == SHA_2
    extract_mock.assert_not_called()
    assert _deletes(db_falsa) == []
    db_falsa.add_all.assert_not_called()
    db_falsa.commit.assert_called_once()


def test_ingest_repo_hash_distinto_bloquea_y_reemplaza_chunks(
    db_falsa: MagicMock,
) -> None:
    doc = _doc_repo(commit_sha=SHA_1, contenido=MD_V1)
    # 1ª lectura sin lock, 2ª lectura con FOR UPDATE
    db_falsa.scalar.side_effect = [doc, doc]

    resultado = ingest_repo_document(
        db=db_falsa,
        client_id="omint",
        repo="org/docs",
        path="docs/api/pagos.md",
        commit_sha=SHA_2,
        file_bytes=MD_V2,
    )

    assert resultado == ResultadoIngestaRepo(
        document_id=doc.id, chunks_count=3, accion="actualizado"
    )
    assert doc.file_hash == hashlib.sha256(MD_V2).hexdigest()
    assert doc.commit_sha == SHA_2
    assert "Versión actualizada" in doc.content

    consulta_lock = db_falsa.scalar.call_args_list[1].args[0]
    sql_lock = str(consulta_lock.compile())
    assert "FOR UPDATE" in sql_lock
    assert "documents.client_id" in sql_lock
    assert "documents.repo" in sql_lock
    assert "documents.path" in sql_lock
    assert "documents.source" in sql_lock

    deletes = _deletes(db_falsa)
    assert len(deletes) == 1
    assert deletes[0].table.name == "chunks"
    assert deletes[0].compile().params == {"document_id_1": doc.id}
    db_falsa.add_all.assert_called_once()
    assert len(db_falsa.add_all.call_args.args[0]) == 3
    db_falsa.commit.assert_called_once()


def test_ingest_repo_si_fallan_embeddings_al_actualizar_no_bloquea_ni_borra(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = _doc_repo(commit_sha=SHA_1, contenido=MD_V1)
    db_falsa.scalar.side_effect = [doc]
    proveedor_roto = MagicMock()
    proveedor_roto.embed_texts.side_effect = RuntimeError("modelo caído")
    monkeypatch.setattr(
        "app.services.ingestion.get_embedding_provider", lambda: proveedor_roto
    )

    with pytest.raises(IngestionError, match="Error al generar embeddings"):
        ingest_repo_document(
            db=db_falsa,
            client_id="omint",
            repo="org/docs",
            path="docs/api/pagos.md",
            commit_sha=SHA_2,
            file_bytes=MD_V2,
        )

    assert db_falsa.scalar.call_count == 1  # no llegó al FOR UPDATE
    assert _deletes(db_falsa) == []
    db_falsa.commit.assert_not_called()
    assert doc.file_hash == hashlib.sha256(MD_V1).hexdigest()
    assert doc.commit_sha == SHA_1


def test_ingest_repo_carrera_al_crear_reintenta_una_vez_y_resuelve(
    db_falsa: MagicMock,
) -> None:
    """Si otro proceso crea el mismo (client_id, repo, path) en el medio, hace rollback y reintenta."""
    doc_creado_por_otro = _doc_repo(commit_sha=SHA_1, contenido=MD_V1)
    documentos = _configurar_db_para_insert(db_falsa)
    # 1ª búsqueda: None (intenta crear y choca); 2ª búsqueda: el doc ya existe; 3ª: conteo de chunks
    db_falsa.scalar.side_effect = [None, doc_creado_por_otro, 2]
    db_falsa.commit.side_effect = [
        IntegrityError(
            "INSERT INTO documents ...",
            {},
            Exception(
                'duplicate key value violates unique constraint "uq_documents_client_repo_path"'
            ),
        ),
        None,  # commit para actualizar commit_sha en el reintento
    ]

    resultado = ingest_repo_document(
        db=db_falsa,
        client_id="omint",
        repo="org/docs",
        path="docs/api/pagos.md",
        commit_sha=SHA_2,
        file_bytes=MD_V1,
    )

    assert len(documentos) == 1
    assert resultado == ResultadoIngestaRepo(
        document_id=doc_creado_por_otro.id,
        chunks_count=2,
        accion="sin_cambios",
    )
    assert doc_creado_por_otro.commit_sha == SHA_2
    db_falsa.rollback.assert_called_once()
    assert db_falsa.commit.call_count == 2


def test_ingest_repo_carrera_al_crear_reintenta_solo_una_vez(db_falsa: MagicMock) -> None:
    """Si el IntegrityError por uq_documents_client_repo_path persiste en el reintento, lanza IngestionError."""
    _configurar_db_para_insert(db_falsa)
    db_falsa.scalar.side_effect = [None, None]
    db_falsa.commit.side_effect = IntegrityError(
        "INSERT INTO documents ...",
        {},
        Exception(
            'duplicate key value violates unique constraint "uq_documents_client_repo_path"'
        ),
    )

    with pytest.raises(IngestionError, match="Error al guardar el documento del repositorio"):
        ingest_repo_document(
            db=db_falsa,
            client_id="omint",
            repo="org/docs",
            path="docs/api/pagos.md",
            commit_sha=SHA_1,
            file_bytes=MD_V1,
        )

    assert db_falsa.rollback.call_count == 2
    assert db_falsa.commit.call_count == 2


def test_ingest_repo_otro_integrity_error_no_reintenta(db_falsa: MagicMock) -> None:
    """Un IntegrityError de otra restricción (ej. FK de cliente) no reintenta y lanza IngestionError."""
    _configurar_db_para_insert(db_falsa)
    db_falsa.scalar.return_value = None
    db_falsa.commit.side_effect = IntegrityError(
        "INSERT INTO documents ...",
        {},
        Exception('insert or update on table "documents" violates foreign key constraint "documents_client_id_fkey"'),
    )

    with pytest.raises(IngestionError, match="Error al guardar el documento del repositorio"):
        ingest_repo_document(
            db=db_falsa,
            client_id="no-existe",
            repo="org/docs",
            path="docs/api/pagos.md",
            commit_sha=SHA_1,
            file_bytes=MD_V1,
        )

    db_falsa.rollback.assert_called_once()
    assert db_falsa.commit.call_count == 1


def test_ingest_repo_restriccion_vieja_client_hash_no_reintenta_y_avisa_recrear_base(
    db_falsa: MagicMock,
) -> None:
    """En una base anterior a M2-03, uq_documents_client_hash no reintenta y pide recrear la base."""
    _configurar_db_para_insert(db_falsa)
    db_falsa.scalar.return_value = None
    db_falsa.commit.side_effect = IntegrityError(
        "INSERT INTO documents ...",
        {},
        Exception(
            'duplicate key value violates unique constraint "uq_documents_client_hash"'
        ),
    )

    with pytest.raises(IngestionError, match="recrear la base"):
        ingest_repo_document(
            db=db_falsa,
            client_id="omint",
            repo="org/docs",
            path="docs/api/pagos.md",
            commit_sha=SHA_1,
            file_bytes=MD_V1,
        )

    db_falsa.rollback.assert_called_once()
    assert db_falsa.commit.call_count == 1


def test_ingest_repo_error_db_al_actualizar_hace_rollback(db_falsa: MagicMock) -> None:
    doc = _doc_repo(commit_sha=SHA_1, contenido=MD_V1)
    db_falsa.scalar.side_effect = [doc, doc]
    db_falsa.commit.side_effect = SQLAlchemyError("conexión perdida")

    with pytest.raises(IngestionError, match="Error al actualizar el documento del repositorio"):
        ingest_repo_document(
            db=db_falsa,
            client_id="omint",
            repo="org/docs",
            path="docs/api/pagos.md",
            commit_sha=SHA_2,
            file_bytes=MD_V2,
        )

    db_falsa.rollback.assert_called_once()
