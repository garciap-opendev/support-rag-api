"""Tests unitarios y de endpoint para la ingesta documental."""

import hashlib
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.models import Chunk, Document
from app.services.ingestion import IngestionError, ingest_pdf_document
from app.services.pdf_extractor import PageText


def _configurar_db_para_insert(db_falsa: MagicMock) -> list[Document]:
    """Configura la sesión simulada para capturar el Document insertado y asignar UUID al flush."""
    documentos_agregados: list[Document] = []

    def _add(obj: object) -> None:
        if isinstance(obj, Document):
            documentos_agregados.append(obj)

    def _flush() -> None:
        for doc in documentos_agregados:
            if doc.id is None:
                doc.id = uuid4()

    db_falsa.scalar.return_value = None
    db_falsa.add.side_effect = _add
    db_falsa.flush.side_effect = _flush
    return documentos_agregados


def test_ingesta_guarda_contenido_completo_y_source_upload(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ingest_pdf_document persiste content completo y source='upload' con campos de GitHub en None."""
    documentos = _configurar_db_para_insert(db_falsa)
    file_bytes = b"%PDF-1.4 contenido de prueba"

    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [
            PageText(page_number=1, text="Primera página del manual."),
            PageText(page_number=2, text="Segunda página con detalles técnicos."),
        ],
    )

    result = ingest_pdf_document(
        db=db_falsa,
        client_id="cliente-demo",
        filename="manual.pdf",
        file_bytes=file_bytes,
    )

    assert len(documentos) == 1
    doc = documentos[0]
    assert doc.client_id == "cliente-demo"
    assert doc.filename == "manual.pdf"
    assert doc.file_hash == hashlib.sha256(file_bytes).hexdigest()
    assert doc.content == "Primera página del manual.\n\nSegunda página con detalles técnicos."
    assert doc.source == "upload"
    assert doc.repo is None
    assert doc.path is None
    assert doc.commit_sha is None

    db_falsa.flush.assert_called_once()
    db_falsa.add_all.assert_called_once()
    chunk_rows = db_falsa.add_all.call_args.args[0]
    assert len(chunk_rows) == 2
    assert all(isinstance(chunk, Chunk) for chunk in chunk_rows)
    assert all(chunk.document_id == doc.id for chunk in chunk_rows)
    assert all(len(chunk.embedding) == 384 for chunk in chunk_rows)
    db_falsa.commit.assert_called_once()
    db_falsa.rollback.assert_not_called()

    assert result.document_id == doc.id
    assert result.chunks_count == 2
    assert result.already_indexed is False


def test_ingesta_idempotente_no_duplica_documento(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si ya existe (client_id, file_hash), devuelve already_indexed=True sin reinsertar."""
    existing_id = uuid4()
    existing_doc = Document(
        id=existing_id,
        client_id="cliente-demo",
        filename="manual.pdf",
        file_hash=hashlib.sha256(b"%PDF-1.4 existente").hexdigest(),
        content="Texto ya indexado.",
        source="upload",
    )
    db_falsa.scalar.side_effect = [existing_doc, 4]

    extract_mock = MagicMock()
    monkeypatch.setattr("app.services.ingestion.extract_text_from_pdf", extract_mock)

    result = ingest_pdf_document(
        db=db_falsa,
        client_id="cliente-demo",
        filename="manual.pdf",
        file_bytes=b"%PDF-1.4 existente",
    )

    assert result.document_id == existing_id
    assert result.chunks_count == 4
    assert result.already_indexed is True
    extract_mock.assert_not_called()
    db_falsa.add.assert_not_called()
    db_falsa.commit.assert_not_called()


def test_ingesta_hace_rollback_si_falla_persistencia(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si ocurre un SQLAlchemyError al guardar, hace rollback y lanza IngestionError."""
    _configurar_db_para_insert(db_falsa)
    db_falsa.commit.side_effect = SQLAlchemyError("fallo de escritura")

    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [PageText(page_number=1, text="Contenido válido.")],
    )

    with pytest.raises(IngestionError, match="Error al guardar el documento"):
        ingest_pdf_document(
            db=db_falsa,
            client_id="cliente-demo",
            filename="manual.pdf",
            file_bytes=b"%PDF-1.4 contenido",
        )

    db_falsa.rollback.assert_called_once()


def test_post_documents_crea_documento_con_content_y_source_upload(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/documents responde 201 y guarda content y source='upload' en Document."""
    documentos = _configurar_db_para_insert(db_falsa)
    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [PageText(page_number=1, text="Guía rápida de soporte.")],
    )

    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("cliente-demo"),
        files={"file": ("guia.pdf", b"%PDF-1.4 guia", "application/pdf")},
    )

    assert respuesta.status_code == 201
    cuerpo = respuesta.json()
    assert len(documentos) == 1
    assert documentos[0].content == "Guía rápida de soporte."
    assert documentos[0].source == "upload"
    assert documentos[0].repo is None
    assert documentos[0].path is None
    assert documentos[0].commit_sha is None
    assert cuerpo["documentId"] == str(documentos[0].id)
    assert cuerpo["chunksCount"] == 1
    assert cuerpo["alreadyIndexed"] is False
