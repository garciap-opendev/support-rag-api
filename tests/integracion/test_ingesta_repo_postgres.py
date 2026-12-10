"""Integración (PostgreSQL + pgvector): ingesta y reemplazo de documentos de repos (M2-16).

Se ejecutan con `pytest -m integracion -v` apuntando `TEST_DATABASE_URL` a una base de pruebas.
"""

from collections.abc import Callable
import hashlib
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Chunk, Cliente, Document
from app.services.embeddings import get_embedding_provider
from app.services.ingestion import (
    IngestionError,
    ResultadoIngestaRepo,
    ingest_markdown_document,
    ingest_repo_document,
)
from app.services.md_extractor import MDWithoutTextError

MD_V1 = (
    "# Guía de pagos\n\n"
    "Introducción a la versión uno del flujo de pagos.\n\n"
    "## Errores frecuentes\n\n"
    "Versión uno: consultar el código de rechazo en el archivo de lote.\n"
).encode("utf-8")

MD_V2 = (
    "# Guía de pagos\n\n"
    "Introducción a la versión dos del flujo de pagos.\n\n"
    "## Errores frecuentes\n\n"
    "Versión dos: consultar el código de rechazo desde el panel web.\n\n"
    "## Reintentos automáticos\n\n"
    "Los pagos rechazados por timeout se reintentan a los 15 minutos.\n\n"
    "## Conciliación\n\n"
    "El reporte diario se genera al cierre de la jornada.\n"
).encode("utf-8")

SHA_1 = "1" * 40
SHA_2 = "2" * 40


def _chunks(db: Session, document_id: UUID) -> list[Chunk]:
    db.expire_all()
    return list(
        db.scalars(
            select(Chunk).where(Chunk.document_id == document_id).order_by(Chunk.chunk_index)
        ).all()
    )


def _documento(db: Session, document_id: UUID) -> Document | None:
    db.expire_all()
    return db.get(Document, document_id)


@pytest.mark.integracion
def test_crear_documento_de_repo_persiste_metadatos_y_chunks(
    db_integracion: Session,
) -> None:
    resultado = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="./docs/api/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )

    assert resultado.accion == "creado"
    assert resultado.chunks_count == 2

    doc = _documento(db_integracion, resultado.document_id)
    assert doc is not None
    assert doc.client_id == "omint"
    assert doc.source == "github"
    assert doc.repo == "org/manuales"
    assert doc.path == "docs/api/pagos.md"
    assert doc.filename == "pagos.md"
    assert doc.commit_sha == SHA_1
    assert doc.file_hash == hashlib.sha256(MD_V1).hexdigest()
    assert "versión uno" in doc.content

    chunks = _chunks(db_integracion, resultado.document_id)
    assert len(chunks) == 2
    assert [c.chunk_index for c in chunks] == [0, 1]
    assert [c.page_number for c in chunks] == [1, 2]
    esperados = get_embedding_provider().embed_texts([c.content for c in chunks])
    for chunk, esperado in zip(chunks, esperados, strict=True):
        assert len(chunk.embedding) == settings.embedding_dimension
        assert list(chunk.embedding) == pytest.approx(esperado, abs=1e-6)


@pytest.mark.integracion
def test_mismo_contenido_y_mismo_commit_devuelve_sin_cambios_sin_reprocesar(
    db_integracion: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primero = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/api/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    ids_antes = [c.id for c in _chunks(db_integracion, primero.document_id)]

    def _no_debe_extraer(_bytes: bytes):
        raise AssertionError("No debía volver a extraer ni vectorizar.")

    monkeypatch.setattr("app.services.ingestion.extract_text_from_md", _no_debe_extraer)

    segundo = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/api/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )

    assert segundo == ResultadoIngestaRepo(
        document_id=primero.document_id,
        chunks_count=len(ids_antes),
        accion="sin_cambios",
    )
    assert [c.id for c in _chunks(db_integracion, primero.document_id)] == ids_antes
    assert _documento(db_integracion, primero.document_id).commit_sha == SHA_1


@pytest.mark.integracion
def test_mismo_contenido_y_commit_distinto_actualiza_solo_commit_sha(
    db_integracion: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primero = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/api/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    ids_antes = [c.id for c in _chunks(db_integracion, primero.document_id)]

    def _no_debe_extraer(_bytes: bytes):
        raise AssertionError("No debía volver a extraer ni vectorizar.")

    monkeypatch.setattr("app.services.ingestion.extract_text_from_md", _no_debe_extraer)

    segundo = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/api/pagos.md",
        commit_sha=SHA_2,
        file_bytes=MD_V1,
    )

    assert segundo == ResultadoIngestaRepo(
        document_id=primero.document_id,
        chunks_count=len(ids_antes),
        accion="sin_cambios",
    )
    assert [c.id for c in _chunks(db_integracion, primero.document_id)] == ids_antes
    doc = _documento(db_integracion, primero.document_id)
    assert doc is not None
    assert doc.commit_sha == SHA_2
    assert doc.file_hash == hashlib.sha256(MD_V1).hexdigest()


@pytest.mark.integracion
def test_contenido_distinto_actualiza_mismo_document_id_y_reemplaza_chunks(
    db_integracion: Session,
) -> None:
    primero = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/api/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    ids_viejos = {c.id for c in _chunks(db_integracion, primero.document_id)}
    assert len(ids_viejos) == 2

    segundo = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/api/pagos.md",
        commit_sha=SHA_2,
        file_bytes=MD_V2,
    )

    assert segundo == ResultadoIngestaRepo(
        document_id=primero.document_id,
        chunks_count=4,
        accion="actualizado",
    )

    doc = _documento(db_integracion, primero.document_id)
    assert doc is not None
    assert doc.source == "github"
    assert doc.repo == "org/manuales"
    assert doc.path == "docs/api/pagos.md"
    assert doc.filename == "pagos.md"
    assert doc.commit_sha == SHA_2
    assert doc.file_hash == hashlib.sha256(MD_V2).hexdigest()
    assert "versión dos" in doc.content
    assert "versión uno" not in doc.content

    chunks = _chunks(db_integracion, primero.document_id)
    assert len(chunks) == 4
    assert ids_viejos.isdisjoint({c.id for c in chunks})
    assert [c.chunk_index for c in chunks] == [0, 1, 2, 3]
    assert all("versión uno" not in c.content.lower() for c in chunks)
    esperados = get_embedding_provider().embed_texts([c.content for c in chunks])
    for chunk, esperado in zip(chunks, esperados, strict=True):
        assert list(chunk.embedding) == pytest.approx(esperado, abs=1e-6)

    total_docs = db_integracion.scalar(
        select(func.count(Document.id)).where(Document.client_id == "omint")
    )
    assert total_docs == 1


@pytest.mark.integracion
def test_paths_equivalentes_apuntan_al_mismo_documento(
    db_integracion: Session,
) -> None:
    primero = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="./docs/a.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    segundo = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/a.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    tercero = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path=".\\docs\\a.md",
        commit_sha=SHA_2,
        file_bytes=MD_V2,
    )

    assert primero.accion == "creado"
    assert segundo.accion == "sin_cambios"
    assert tercero.accion == "actualizado"
    assert primero.document_id == segundo.document_id == tercero.document_id

    total_docs = db_integracion.scalar(
        select(func.count(Document.id)).where(Document.client_id == "omint")
    )
    assert total_docs == 1
    assert _documento(db_integracion, primero.document_id).path == "docs/a.md"


@pytest.mark.integracion
def test_mismo_contenido_en_distintos_repos_y_distintos_paths_crea_documentos_distintos(
    db_integracion: Session,
) -> None:
    r1 = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/repo-a",
        path="README.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    r2 = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/repo-b",
        path="README.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    r3 = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/repo-a",
        path="docs/README.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )

    assert [r1.accion, r2.accion, r3.accion] == ["creado", "creado", "creado"]
    assert len({r1.document_id, r2.document_id, r3.document_id}) == 3

    total_docs = db_integracion.scalar(
        select(func.count(Document.id)).where(Document.client_id == "omint")
    )
    assert total_docs == 3


@pytest.mark.integracion
def test_mismo_contenido_que_upload_existente_crea_doc_repo_sin_tocar_upload(
    db_integracion: Session,
) -> None:
    upload = ingest_markdown_document(
        db=db_integracion,
        client_id="omint",
        filename="pagos.md",
        file_bytes=MD_V1,
    )
    assert upload.already_indexed is False
    chunks_upload_antes = [c.id for c in _chunks(db_integracion, upload.document_id)]

    repo_res = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )

    assert repo_res.accion == "creado"
    assert repo_res.document_id != upload.document_id

    doc_upload = _documento(db_integracion, upload.document_id)
    doc_repo = _documento(db_integracion, repo_res.document_id)
    assert doc_upload is not None
    assert doc_repo is not None
    assert doc_upload.source == "upload"
    assert doc_upload.repo is None
    assert doc_upload.path is None
    assert [c.id for c in _chunks(db_integracion, upload.document_id)] == chunks_upload_antes
    assert doc_repo.source == "github"
    assert doc_repo.repo == "org/manuales"
    assert doc_repo.path == "docs/pagos.md"


@pytest.mark.integracion
def test_reemplazo_es_atomico_si_falla_la_base_a_mitad_de_la_transaccion(
    db_integracion: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si Postgres rechaza los chunks nuevos (tras borrar los viejos), la versión anterior queda intacta."""
    primero = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/api/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    chunks_antes = [(c.id, c.content) for c in _chunks(db_integracion, primero.document_id)]

    import app.services.ingestion as ingestion

    filas_originales = ingestion._filas_chunks

    def _filas_con_dimension_invalida(document_id, contenido):
        filas = filas_originales(document_id, contenido)
        filas[-1].embedding = [0.1, 0.2, 0.3]  # vector(384) en Postgres: falla al hacer flush
        return filas

    monkeypatch.setattr(ingestion, "_filas_chunks", _filas_con_dimension_invalida)

    with pytest.raises(IngestionError):
        ingest_repo_document(
            db=db_integracion,
            client_id="omint",
            repo="org/manuales",
            path="docs/api/pagos.md",
            commit_sha=SHA_2,
            file_bytes=MD_V2,
        )

    doc = _documento(db_integracion, primero.document_id)
    assert doc is not None
    assert doc.file_hash == hashlib.sha256(MD_V1).hexdigest()
    assert doc.commit_sha == SHA_1
    assert "versión uno" in doc.content
    assert [(c.id, c.content) for c in _chunks(db_integracion, primero.document_id)] == chunks_antes


@pytest.mark.integracion
def test_aislamiento_por_cliente_mismo_repo_y_path(
    db_integracion: Session,
    crear_cliente: Callable[..., Cliente],
) -> None:
    crear_cliente("demo", "Demo")

    res_omint = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    res_demo = ingest_repo_document(
        db=db_integracion,
        client_id="demo",
        repo="org/manuales",
        path="docs/pagos.md",
        commit_sha=SHA_2,
        file_bytes=MD_V2,
    )

    assert res_omint.accion == "creado"
    assert res_demo.accion == "creado"
    assert res_omint.document_id != res_demo.document_id

    doc_omint = _documento(db_integracion, res_omint.document_id)
    doc_demo = _documento(db_integracion, res_demo.document_id)
    assert doc_omint is not None and doc_demo is not None
    assert doc_omint.client_id == "omint"
    assert doc_omint.commit_sha == SHA_1
    assert doc_omint.file_hash == hashlib.sha256(MD_V1).hexdigest()
    assert doc_demo.client_id == "demo"
    assert doc_demo.commit_sha == SHA_2
    assert doc_demo.file_hash == hashlib.sha256(MD_V2).hexdigest()


@pytest.mark.integracion
def test_md_sin_texto_lanza_error_y_no_altera_version_previa(
    db_integracion: Session,
) -> None:
    primero = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales",
        path="docs/pagos.md",
        commit_sha=SHA_1,
        file_bytes=MD_V1,
    )
    chunks_antes = [c.id for c in _chunks(db_integracion, primero.document_id)]

    with pytest.raises(MDWithoutTextError):
        ingest_repo_document(
            db=db_integracion,
            client_id="omint",
            repo="org/manuales",
            path="docs/pagos.md",
            commit_sha=SHA_2,
            file_bytes=b"   \n\n  ",
        )

    doc = _documento(db_integracion, primero.document_id)
    assert doc is not None
    assert doc.commit_sha == SHA_1
    assert [c.id for c in _chunks(db_integracion, primero.document_id)] == chunks_antes
