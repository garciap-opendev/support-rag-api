"""PUT /api/documents/{id} (actualizar documento) y aviso al reenviar uno ya indexado."""

import hashlib
import logging
from unittest.mock import MagicMock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.sql.dml import Delete

from app.config import settings
from app.models import Chunk, Cliente, Document
from app.services.documentos import DocumentoNoEncontradoError
from app.services.ingestion import (
    ActualizacionResult,
    DocumentoDuplicadoError,
    IngestionError,
    IngestionResult,
    ingest_pdf_document,
    update_markdown_document,
    update_pdf_document,
)
from app.services.pdf_extractor import PageText, PDFWithoutTextError

PDF_VIEJO = b"%PDF-1.4 version vieja"
PDF_NUEVO = b"%PDF-1.4 version nueva"


def _documento(cliente_id: str = "cliente-demo", contenido: bytes = PDF_VIEJO) -> Document:
    return Document(
        id=uuid4(),
        client_id=cliente_id,
        filename="manual.pdf",
        file_hash=hashlib.sha256(contenido).hexdigest(),
        content="Texto viejo.",
        source="upload",
    )


def _deletes(db: MagicMock) -> list[Delete]:
    return [c.args[0] for c in db.execute.call_args_list if isinstance(c.args[0], Delete)]


def _assert_error(respuesta, status: int, codigo: str) -> dict:
    assert respuesta.status_code == status
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == codigo
    return cuerpo


# --- Servicio: update_*_document --------------------------------------------------------


def test_actualizar_reemplaza_contenido_y_recalcula_chunks_en_una_transaccion(
    db_falsa: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Borra los chunks viejos, actualiza el documento e inserta chunks nuevos con embeddings."""
    doc = _documento()
    db_falsa.scalar.side_effect = [doc, None]  # documento del cliente; sin otro con el mismo hash
    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [
            PageText(page_number=1, text="Primera página nueva."),
            PageText(page_number=2, text="Segunda página nueva."),
        ],
    )

    result = update_pdf_document(
        db=db_falsa,
        client_id="cliente-demo",
        document_id=doc.id,
        filename="manual-v2.pdf",
        file_bytes=PDF_NUEVO,
    )

    assert result == ActualizacionResult(document_id=doc.id, chunks_count=2, updated=True)
    assert doc.filename == "manual-v2.pdf"
    assert doc.file_hash == hashlib.sha256(PDF_NUEVO).hexdigest()
    assert doc.content == "Primera página nueva.\n\nSegunda página nueva."
    assert doc.source == "upload"

    deletes = _deletes(db_falsa)
    assert len(deletes) == 1
    assert deletes[0].table.name == "chunks"
    assert deletes[0].compile().params == {"document_id_1": doc.id}

    db_falsa.add_all.assert_called_once()
    chunk_rows = db_falsa.add_all.call_args.args[0]
    assert len(chunk_rows) == 2
    assert all(isinstance(chunk, Chunk) for chunk in chunk_rows)
    assert all(chunk.document_id == doc.id for chunk in chunk_rows)
    assert [chunk.chunk_index for chunk in chunk_rows] == [0, 1]
    assert all(len(chunk.embedding) == settings.embedding_dimension for chunk in chunk_rows)
    assert db_falsa.flush.called
    db_falsa.commit.assert_called_once()
    db_falsa.rollback.assert_not_called()
    db_falsa.add.assert_not_called()  # no crea un documento nuevo


def test_actualizar_busca_por_id_y_client_id_con_lock(
    db_falsa: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La consulta del documento filtra por id y client_id y usa SELECT ... FOR UPDATE."""
    db_falsa.scalar.side_effect = [None]
    document_id = uuid4()
    extract_mock = MagicMock()
    monkeypatch.setattr("app.services.ingestion.extract_text_from_pdf", extract_mock)

    with pytest.raises(DocumentoNoEncontradoError):
        update_pdf_document(
            db=db_falsa,
            client_id="cliente-demo",
            document_id=document_id,
            filename="manual.pdf",
            file_bytes=PDF_NUEVO,
        )

    consulta = db_falsa.scalar.call_args_list[0].args[0]
    sql = str(consulta.compile())
    assert "documents.id" in sql
    assert "documents.client_id" in sql
    assert "FOR UPDATE" in sql
    assert set(consulta.compile().params.values()) == {document_id, "cliente-demo"}
    extract_mock.assert_not_called()
    db_falsa.execute.assert_not_called()
    db_falsa.commit.assert_not_called()


def test_actualizar_con_mismo_contenido_no_reprocesa(
    db_falsa: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si el hash coincide con el del documento, devuelve updated=False sin escribir nada."""
    doc = _documento(contenido=PDF_VIEJO)
    db_falsa.scalar.side_effect = [doc, 4]
    extract_mock = MagicMock()
    monkeypatch.setattr("app.services.ingestion.extract_text_from_pdf", extract_mock)

    result = update_pdf_document(
        db=db_falsa,
        client_id="cliente-demo",
        document_id=doc.id,
        filename="otro-nombre.pdf",
        file_bytes=PDF_VIEJO,
    )

    assert result == ActualizacionResult(document_id=doc.id, chunks_count=4, updated=False)
    assert doc.filename == "manual.pdf"
    extract_mock.assert_not_called()
    assert _deletes(db_falsa) == []
    db_falsa.add_all.assert_not_called()
    db_falsa.commit.assert_not_called()


def test_actualizar_con_contenido_de_otro_documento_del_cliente_es_duplicado(
    db_falsa: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No rompe la deduplicación: si el contenido ya es otro documento del cliente, falla."""
    doc = _documento()
    otro_id = uuid4()
    db_falsa.scalar.side_effect = [doc, otro_id]
    extract_mock = MagicMock()
    monkeypatch.setattr("app.services.ingestion.extract_text_from_pdf", extract_mock)

    with pytest.raises(DocumentoDuplicadoError) as exc_info:
        update_pdf_document(
            db=db_falsa,
            client_id="cliente-demo",
            document_id=doc.id,
            filename="manual.pdf",
            file_bytes=PDF_NUEVO,
        )

    assert exc_info.value.documento_existente_id == otro_id
    assert str(otro_id) in str(exc_info.value)
    # La búsqueda del duplicado se limita al mismo cliente y excluye al propio documento.
    consulta_duplicado = str(db_falsa.scalar.call_args_list[1].args[0].compile())
    assert "documents.client_id" in consulta_duplicado
    assert "documents.file_hash" in consulta_duplicado
    assert "documents.id !=" in consulta_duplicado
    extract_mock.assert_not_called()
    db_falsa.commit.assert_not_called()
    assert doc.file_hash == hashlib.sha256(PDF_VIEJO).hexdigest()


def test_actualizar_hace_rollback_si_falla_la_persistencia(
    db_falsa: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un SQLAlchemyError al guardar hace rollback y lanza IngestionError."""
    doc = _documento()
    db_falsa.scalar.side_effect = [doc, None]
    db_falsa.commit.side_effect = SQLAlchemyError("fallo de escritura")
    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [PageText(page_number=1, text="Contenido nuevo.")],
    )

    with pytest.raises(IngestionError, match="Error al actualizar el documento"):
        update_pdf_document(
            db=db_falsa,
            client_id="cliente-demo",
            document_id=doc.id,
            filename="manual.pdf",
            file_bytes=PDF_NUEVO,
        )

    db_falsa.rollback.assert_called_once()


def test_actualizar_carrera_con_unique_client_hash_es_duplicado(
    db_falsa: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si el commit choca con uq_documents_client_hash (carrera), hace rollback y es duplicado."""
    doc = _documento()
    db_falsa.scalar.side_effect = [doc, None]
    db_falsa.commit.side_effect = IntegrityError(
        "UPDATE documents ...",
        {},
        Exception('duplicate key value violates unique constraint "uq_documents_client_hash"'),
    )
    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [PageText(page_number=1, text="Contenido nuevo.")],
    )

    with pytest.raises(DocumentoDuplicadoError):
        update_pdf_document(
            db=db_falsa,
            client_id="cliente-demo",
            document_id=doc.id,
            filename="manual.pdf",
            file_bytes=PDF_NUEVO,
        )

    db_falsa.rollback.assert_called_once()


def test_actualizar_si_fallan_los_embeddings_no_toca_la_base(
    db_falsa: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Los embeddings se generan antes de escribir: si fallan, no se borra ningún chunk."""
    doc = _documento()
    db_falsa.scalar.side_effect = [doc, None]
    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [PageText(page_number=1, text="Contenido nuevo.")],
    )
    proveedor_roto = MagicMock()
    proveedor_roto.embed_texts.side_effect = RuntimeError("modelo caído")
    monkeypatch.setattr(
        "app.services.ingestion.get_embedding_provider", lambda: proveedor_roto
    )

    with pytest.raises(IngestionError, match="Error al generar embeddings"):
        update_pdf_document(
            db=db_falsa,
            client_id="cliente-demo",
            document_id=doc.id,
            filename="manual.pdf",
            file_bytes=PDF_NUEVO,
        )

    assert _deletes(db_falsa) == []
    db_falsa.add_all.assert_not_called()
    db_falsa.commit.assert_not_called()
    db_falsa.rollback.assert_called_once()
    assert doc.content == "Texto viejo."


def test_actualizar_md_usa_el_lector_de_markdown(db_falsa: MagicMock) -> None:
    """update_markdown_document separa por secciones `##` como la ingesta de .md."""
    doc = _documento(contenido=b"# Viejo\n")
    db_falsa.scalar.side_effect = [doc, None]
    md = "# Manual\n\nIntro.\n\n## Alta\n\nAlta de usuarios.\n".encode()

    result = update_markdown_document(
        db=db_falsa,
        client_id="cliente-demo",
        document_id=doc.id,
        filename="manual.md",
        file_bytes=md,
    )

    assert result.updated is True
    assert result.chunks_count == 2
    chunk_rows = db_falsa.add_all.call_args.args[0]
    assert [chunk.page_number for chunk in chunk_rows] == [1, 2]
    assert doc.file_hash == hashlib.sha256(md).hexdigest()


# --- Endpoint: PUT /api/documents/{document_id} ----------------------------------------


def test_put_actualiza_documento_200(
    client: TestClient, auth_headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PUT con un PDF nuevo responde 200 updated=true usando el clienteId del token."""
    document_id = uuid4()
    llamadas: list[dict] = []

    def _update(**kwargs) -> ActualizacionResult:
        llamadas.append(kwargs)
        return ActualizacionResult(document_id=document_id, chunks_count=3, updated=True)

    monkeypatch.setattr("app.api.documents.update_pdf_document", _update)

    respuesta = client.put(
        f"/api/documents/{document_id}",
        headers=auth_headers("omint"),
        files={"file": ("manual-v2.pdf", PDF_NUEVO, "application/pdf")},
    )

    assert respuesta.status_code == 200
    assert respuesta.json() == {
        "documentId": str(document_id),
        "chunksCount": 3,
        "updated": True,
        "message": "Documento actualizado correctamente.",
    }
    assert len(llamadas) == 1
    assert llamadas[0]["client_id"] == "omint"
    assert llamadas[0]["document_id"] == document_id
    assert llamadas[0]["filename"] == "manual-v2.pdf"
    assert llamadas[0]["file_bytes"] == PDF_NUEVO


def test_put_md_usa_actualizacion_de_markdown(
    client: TestClient, auth_headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = uuid4()
    md_mock = MagicMock(
        return_value=ActualizacionResult(document_id=document_id, chunks_count=2, updated=True)
    )
    pdf_mock = MagicMock()
    monkeypatch.setattr("app.api.documents.update_markdown_document", md_mock)
    monkeypatch.setattr("app.api.documents.update_pdf_document", pdf_mock)

    respuesta = client.put(
        f"/api/documents/{document_id}",
        headers=auth_headers("omint"),
        files={"file": ("guia.MD", b"# Guia\n\nTexto nuevo.\n", "text/markdown")},
    )

    assert respuesta.status_code == 200
    md_mock.assert_called_once()
    pdf_mock.assert_not_called()


def test_put_mismo_contenido_200_sin_cambios(
    client: TestClient, auth_headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = uuid4()
    monkeypatch.setattr(
        "app.api.documents.update_pdf_document",
        lambda **_kwargs: ActualizacionResult(
            document_id=document_id, chunks_count=4, updated=False
        ),
    )

    respuesta = client.put(
        f"/api/documents/{document_id}",
        headers=auth_headers("omint"),
        files={"file": ("manual.pdf", PDF_VIEJO, "application/pdf")},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["updated"] is False
    assert cuerpo["chunksCount"] == 4
    assert "no se realizaron cambios" in cuerpo["message"]


def test_put_documento_inexistente_o_de_otro_cliente_404(
    client: TestClient, auth_headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_encontrado(**kwargs) -> None:
        raise DocumentoNoEncontradoError(kwargs["document_id"])

    monkeypatch.setattr("app.api.documents.update_pdf_document", _no_encontrado)

    respuesta = client.put(
        f"/api/documents/{uuid4()}",
        headers=auth_headers("demo"),
        files={"file": ("manual.pdf", PDF_NUEVO, "application/pdf")},
    )

    cuerpo = _assert_error(respuesta, 404, "DOCUMENT_NOT_FOUND")
    assert cuerpo["mensaje"] == "El documento no existe."


def test_put_contenido_de_otro_documento_409(
    client: TestClient, auth_headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    otro_id = uuid4()

    def _duplicado(**_kwargs) -> None:
        raise DocumentoDuplicadoError(otro_id)

    monkeypatch.setattr("app.api.documents.update_pdf_document", _duplicado)

    respuesta = client.put(
        f"/api/documents/{uuid4()}",
        headers=auth_headers("omint"),
        files={"file": ("manual.pdf", PDF_NUEVO, "application/pdf")},
    )

    cuerpo = _assert_error(respuesta, 409, "DUPLICATE_DOCUMENT")
    assert str(otro_id) in cuerpo["mensaje"]


def test_put_error_interno_500_sin_detalle(
    client: TestClient, auth_headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _falla(**_kwargs) -> None:
        raise IngestionError("password=secreta en la base")

    monkeypatch.setattr("app.api.documents.update_pdf_document", _falla)

    respuesta = client.put(
        f"/api/documents/{uuid4()}",
        headers=auth_headers("omint"),
        files={"file": ("manual.pdf", PDF_NUEVO, "application/pdf")},
    )

    cuerpo = _assert_error(respuesta, 500, "INTERNAL_ERROR")
    assert "secreta" not in cuerpo["mensaje"]


@pytest.mark.parametrize(
    ("files", "status", "codigo"),
    [
        (None, 400, "BAD_REQUEST"),
        ({"file": ("notas.txt", b"hola", "text/plain")}, 400, "UNSUPPORTED_FILE_TYPE"),
        ({"file": ("vacio.pdf", b"", "application/pdf")}, 400, "EMPTY_FILE"),
        ({"file": ("falso.pdf", b"no soy pdf", "application/pdf")}, 400, "INVALID_PDF"),
        ({"file": ("binario.md", b"\x00\x01", "text/markdown")}, 400, "INVALID_MD"),
    ],
)
def test_put_valida_el_archivo_igual_que_post(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    files,
    status: int,
    codigo: str,
) -> None:
    """PUT aplica las mismas reglas de archivo que POST y no llama al servicio si fallan."""
    pdf_mock, md_mock = MagicMock(), MagicMock()
    monkeypatch.setattr("app.api.documents.update_pdf_document", pdf_mock)
    monkeypatch.setattr("app.api.documents.update_markdown_document", md_mock)

    respuesta = client.put(
        f"/api/documents/{uuid4()}", headers=auth_headers("omint"), files=files
    )

    _assert_error(respuesta, status, codigo)
    pdf_mock.assert_not_called()
    md_mock.assert_not_called()


def test_put_archivo_muy_grande_413(
    client: TestClient, auth_headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    pdf_mock = MagicMock()
    monkeypatch.setattr("app.api.documents.update_pdf_document", pdf_mock)

    respuesta = client.put(
        f"/api/documents/{uuid4()}",
        headers=auth_headers("omint"),
        files={"file": ("grande.pdf", b"%PDF-" + b"0" * (1024 * 1024), "application/pdf")},
    )

    _assert_error(respuesta, 413, "FILE_TOO_LARGE")
    pdf_mock.assert_not_called()


def test_put_sin_token_401(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf_mock = MagicMock()
    monkeypatch.setattr("app.api.documents.update_pdf_document", pdf_mock)

    respuesta = client.put(
        f"/api/documents/{uuid4()}",
        files={"file": ("manual.pdf", PDF_NUEVO, "application/pdf")},
    )

    _assert_error(respuesta, 401, "TOKEN_MISSING")
    assert respuesta.headers["WWW-Authenticate"] == "Bearer"
    pdf_mock.assert_not_called()


@pytest.mark.parametrize(
    "cliente_en_db",
    [None, Cliente(id="inactivo", nombre="Inactivo", activo=False)],
)
def test_put_cliente_desconocido_o_inactivo_400(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    cliente_en_db,
) -> None:
    """PUT valida que el clienteId del token exista y esté activo antes de procesar el archivo."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = cliente_en_db
    pdf_mock = MagicMock()
    monkeypatch.setattr("app.api.documents.update_pdf_document", pdf_mock)

    respuesta = client.put(
        f"/api/documents/{uuid4()}",
        headers=auth_headers("inactivo"),
        files={"file": ("manual.pdf", PDF_NUEVO, "application/pdf")},
    )

    cuerpo = _assert_error(respuesta, 400, "UNKNOWN_CLIENT")
    assert cuerpo["mensaje"] == "El cliente 'inactivo' no existe o está inactivo."
    pdf_mock.assert_not_called()


def test_put_pdf_sin_texto_400_hace_rollback(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PUT con un PDF sin texto extraíble responde 400 PDF_WITHOUT_TEXT y libera el lock."""
    doc = _documento(cliente_id="omint")
    db_falsa.scalar.side_effect = [doc, None]

    def _sin_texto(_bytes: bytes) -> None:
        raise PDFWithoutTextError("El PDF no contiene texto extraíble.")

    monkeypatch.setattr("app.services.ingestion.extract_text_from_pdf", _sin_texto)

    respuesta = client.put(
        f"/api/documents/{doc.id}",
        headers=auth_headers("omint"),
        files={"file": ("escaneado.pdf", PDF_NUEVO, "application/pdf")},
    )

    _assert_error(respuesta, 400, "PDF_WITHOUT_TEXT")
    assert _deletes(db_falsa) == []
    db_falsa.commit.assert_not_called()
    db_falsa.rollback.assert_called_once()


def test_put_md_solo_espacios_400_empty_file_hace_rollback(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
) -> None:
    """PUT con un .md solo de espacios responde 400 EMPTY_FILE y hace rollback sin tocar la DB."""
    doc = _documento(cliente_id="omint")
    db_falsa.scalar.side_effect = [doc, None]

    respuesta = client.put(
        f"/api/documents/{doc.id}",
        headers=auth_headers("omint"),
        files={"file": ("blanco.md", b"   \n\t  \n", "text/markdown")},
    )

    _assert_error(respuesta, 400, "EMPTY_FILE")
    assert _deletes(db_falsa) == []
    db_falsa.commit.assert_not_called()
    db_falsa.rollback.assert_called_once()


def test_put_id_no_uuid_422(client: TestClient, auth_headers) -> None:
    respuesta = client.put(
        "/api/documents/no-es-uuid",
        headers=auth_headers("omint"),
        files={"file": ("manual.pdf", PDF_NUEVO, "application/pdf")},
    )

    cuerpo = _assert_error(respuesta, 422, "VALIDATION_ERROR")
    assert "document_id" in cuerpo["mensaje"]


def test_put_sobre_coleccion_sigue_siendo_405(client: TestClient) -> None:
    """`PUT /api/documents` (sin id) no existe: solo se actualiza un documento concreto."""
    respuesta = client.put("/api/documents")

    _assert_error(respuesta, 405, "METHOD_NOT_ALLOWED")


def test_put_emite_log_de_ingesta_con_metodo_y_ruta(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    document_id = uuid4()
    monkeypatch.setattr(
        "app.api.documents.update_pdf_document",
        lambda **_kwargs: ActualizacionResult(
            document_id=document_id, chunks_count=2, updated=True
        ),
    )

    with caplog.at_level(logging.INFO, logger="app.api.documents"):
        respuesta = client.put(
            f"/api/documents/{document_id}",
            headers=auth_headers("omint"),
            files={"file": ("manual.pdf", PDF_NUEVO, "application/pdf")},
        )

    assert respuesta.status_code == 200
    registros = [
        r
        for r in caplog.records
        if r.name == "app.api.documents" and r.getMessage().startswith("Ingesta ")
    ]
    assert len(registros) == 1
    mensaje = registros[0].getMessage()
    assert mensaje.startswith(f"Ingesta PUT /api/documents/{document_id} ")
    assert "clienteId=omint" in mensaje
    assert "archivo=manual.pdf" in mensaje
    assert "fragmentos=2" in mensaje
    assert "estado=actualizado" in mensaje
    assert "codigo=200" in mensaje


# --- Aviso al reenviar un documento ya indexado (POST) -----------------------------------


def test_post_documento_ya_indexado_incluye_aviso_de_put(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reenviar el mismo archivo: 200 alreadyIndexed, sin reprocesar, y aviso para usar PUT."""
    existente = _documento(cliente_id="omint", contenido=PDF_VIEJO)
    db_falsa.scalar.side_effect = [existente, 4]
    extract_mock = MagicMock()
    monkeypatch.setattr("app.services.ingestion.extract_text_from_pdf", extract_mock)

    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual.pdf", PDF_VIEJO, "application/pdf")},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["documentId"] == str(existente.id)
    assert cuerpo["chunksCount"] == 4
    assert cuerpo["alreadyIndexed"] is True
    assert cuerpo["message"] == "El documento ya estaba indexado para este cliente."
    assert f"PUT /api/documents/{existente.id}" in cuerpo["warning"]
    assert "actualizar" in cuerpo["warning"]
    extract_mock.assert_not_called()
    db_falsa.add.assert_not_called()
    db_falsa.add_all.assert_not_called()
    db_falsa.commit.assert_not_called()


def test_post_documento_nuevo_no_incluye_aviso(
    client: TestClient, auth_headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El 201 conserva exactamente el formato anterior (sin campo `warning`)."""
    document_id = uuid4()
    monkeypatch.setattr(
        "app.api.documents.ingest_pdf_document",
        lambda **_kwargs: IngestionResult(
            document_id=document_id, chunks_count=1, already_indexed=False
        ),
    )

    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual.pdf", PDF_NUEVO, "application/pdf")},
    )

    assert respuesta.status_code == 201
    assert respuesta.json() == {
        "documentId": str(document_id),
        "chunksCount": 1,
        "alreadyIndexed": False,
        "message": "Documento indexado correctamente.",
    }


def test_ingesta_duplicada_no_reprocesa_aunque_exista_put(
    db_falsa: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regresión de deduplicación: el servicio de POST sigue devolviendo already_indexed."""
    existente = _documento(contenido=PDF_VIEJO)
    db_falsa.scalar.side_effect = [existente, 2]
    extract_mock = MagicMock()
    monkeypatch.setattr("app.services.ingestion.extract_text_from_pdf", extract_mock)

    result = ingest_pdf_document(
        db=db_falsa,
        client_id="cliente-demo",
        filename="copia.pdf",
        file_bytes=PDF_VIEJO,
    )

    assert result == IngestionResult(
        document_id=existente.id, chunks_count=2, already_indexed=True
    )
    assert isinstance(result.document_id, UUID)
    extract_mock.assert_not_called()
    db_falsa.commit.assert_not_called()
