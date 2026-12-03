"""Tipos de archivo aceptados (.pdf y .md) y rechazo del resto (#6)."""

from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.services.ingestion import IngestionResult
from app.services.md_extractor import InvalidMDError, extract_text_from_md
from app.services.pdf_extractor import InvalidPDFError
from app.services.tipos_archivo import (
    TipoArchivo,
    TipoNoPermitidoError,
    detectar_tipo,
    validar_contenido,
)

PDF = b"%PDF-1.4 contenido"
MD = "# Manual\n\nPara reiniciar mantené presionado el botón.\n".encode("utf-8")
MD_BINARIO = b"# titulo\x00\xff\xfe\x00binario"
MENSAJE_TIPO = "Tipo de archivo no permitido. Se aceptan .pdf y .md."


def _resultado() -> IngestionResult:
    return IngestionResult(document_id=uuid4(), chunks_count=1, already_indexed=False)


@pytest.fixture
def ingestas(monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    """Reemplaza las dos ingestas por mocks para ver a cuál va cada archivo."""
    pdf = MagicMock(return_value=_resultado())
    md = MagicMock(return_value=_resultado())
    monkeypatch.setattr("app.api.documents.ingest_pdf_document", pdf)
    monkeypatch.setattr("app.api.documents.ingest_markdown_document", md)
    return {"pdf": pdf, "md": md}


def _subir(
    client: TestClient,
    auth_headers,
    nombre: str,
    contenido: bytes,
    content_type: str = "application/octet-stream",
):
    return client.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": (nombre, contenido, content_type)},
    )


def _assert_error(respuesta, codigo: str) -> dict:
    assert respuesta.status_code == 400
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == codigo
    return cuerpo


# --- Endpoint: aceptados ----------------------------------------------------------


@pytest.mark.parametrize("nombre", ["manual.pdf", "MANUAL.PDF", "Manual.Pdf"])
def test_pdf_valido_va_a_la_ingesta_de_pdf(
    client: TestClient, auth_headers, ingestas: dict[str, MagicMock], nombre: str
) -> None:
    respuesta = _subir(client, auth_headers, nombre, PDF)

    assert respuesta.status_code == 201
    ingestas["pdf"].assert_called_once()
    assert ingestas["pdf"].call_args.kwargs["file_bytes"] == PDF
    ingestas["md"].assert_not_called()


@pytest.mark.parametrize("nombre", ["manual.md", "MANUAL.MD"])
def test_md_valido_va_a_la_ingesta_de_md(
    client: TestClient, auth_headers, ingestas: dict[str, MagicMock], nombre: str
) -> None:
    respuesta = _subir(client, auth_headers, nombre, MD, "text/markdown")

    assert respuesta.status_code == 201
    ingestas["md"].assert_called_once()
    assert ingestas["md"].call_args.kwargs["file_bytes"] == MD
    ingestas["pdf"].assert_not_called()


def test_no_confia_en_el_content_type(
    client: TestClient, auth_headers, ingestas: dict[str, MagicMock]
) -> None:
    """Un .txt con Content-Type application/pdf igual se rechaza: manda la extensión."""
    respuesta = _subir(client, auth_headers, "notas.txt", PDF, "application/pdf")

    _assert_error(respuesta, "UNSUPPORTED_FILE_TYPE")


# --- Endpoint: rechazados -----------------------------------------------------------


@pytest.mark.parametrize(
    "nombre", ["notas.txt", "informe.docx", "foto.png", "sin-extension", "manual.pdf.exe", "datos.markdown"]
)
def test_tipo_no_permitido_400_y_no_ingesta(
    client: TestClient, auth_headers, ingestas: dict[str, MagicMock], nombre: str
) -> None:
    respuesta = _subir(client, auth_headers, nombre, b"cualquier cosa")

    cuerpo = _assert_error(respuesta, "UNSUPPORTED_FILE_TYPE")
    assert cuerpo["mensaje"] == MENSAJE_TIPO
    ingestas["pdf"].assert_not_called()
    ingestas["md"].assert_not_called()


def test_pdf_con_contenido_que_no_es_pdf_400_invalid_pdf(
    client: TestClient, auth_headers, ingestas: dict[str, MagicMock]
) -> None:
    respuesta = _subir(client, auth_headers, "falso.pdf", b"esto es texto, no un PDF")

    _assert_error(respuesta, "INVALID_PDF")
    ingestas["pdf"].assert_not_called()


@pytest.mark.parametrize("contenido", [MD_BINARIO, b"\xff\xfe\xfa texto latin-1 roto \xe9"])
def test_md_binario_o_utf8_invalido_400_invalid_md(
    client: TestClient, auth_headers, ingestas: dict[str, MagicMock], contenido: bytes
) -> None:
    respuesta = _subir(client, auth_headers, "binario.md", contenido)

    _assert_error(respuesta, "INVALID_MD")
    ingestas["md"].assert_not_called()


def test_extension_se_valida_antes_del_413(
    client: TestClient,
    auth_headers,
    ingestas: dict[str, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un .txt que además supera el límite da UNSUPPORTED_FILE_TYPE, no 413."""
    monkeypatch.setattr("app.config.settings.max_upload_mb", 1)

    respuesta = _subir(client, auth_headers, "enorme.txt", b"0" * (1024 * 1024 + 1))

    _assert_error(respuesta, "UNSUPPORTED_FILE_TYPE")


def test_vacio_se_valida_antes_que_el_contenido(
    client: TestClient, auth_headers, ingestas: dict[str, MagicMock]
) -> None:
    """Un .pdf de 0 bytes da EMPTY_FILE (no INVALID_PDF)."""
    respuesta = _subir(client, auth_headers, "vacio.pdf", b"")

    _assert_error(respuesta, "EMPTY_FILE")


def test_cliente_desconocido_se_valida_antes_que_el_tipo(
    client: TestClient, auth_headers, db_falsa: MagicMock, ingestas: dict[str, MagicMock]
) -> None:
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = None

    respuesta = _subir(client, auth_headers, "notas.txt", b"x")

    _assert_error(respuesta, "UNKNOWN_CLIENT")


# --- Funciones de tipos y lector de .md -------------------------------------------------


@pytest.mark.parametrize(
    ("nombre", "tipo"),
    [("a.pdf", TipoArchivo.PDF), ("A.PDF", TipoArchivo.PDF), (" a.md ", TipoArchivo.MD), ("a.MD", TipoArchivo.MD)],
)
def test_detectar_tipo(nombre: str, tipo: TipoArchivo) -> None:
    assert detectar_tipo(nombre) is tipo


@pytest.mark.parametrize("nombre", ["a.txt", "a", ".md", "a.md.zip", "a.pdfx"])
def test_detectar_tipo_rechaza(nombre: str) -> None:
    with pytest.raises(TipoNoPermitidoError):
        detectar_tipo(nombre)


def test_validar_contenido() -> None:
    validar_contenido(TipoArchivo.PDF, PDF)
    validar_contenido(TipoArchivo.MD, MD)
    validar_contenido(TipoArchivo.MD, b"\xef\xbb\xbf# con BOM")
    with pytest.raises(InvalidPDFError):
        validar_contenido(TipoArchivo.PDF, MD)
    with pytest.raises(InvalidMDError):
        validar_contenido(TipoArchivo.MD, MD_BINARIO)


def test_lector_md_minimo_devuelve_una_pagina() -> None:
    paginas = extract_text_from_md(b"\xef\xbb\xbf\n# Titulo\n\nTexto.\n")

    assert len(paginas) == 1
    assert paginas[0].page_number == 1
    assert paginas[0].text == "# Titulo\n\nTexto."


def test_lector_md_sin_texto_devuelve_lista_vacia() -> None:
    assert extract_text_from_md(b"  \n\t ") == []


def test_md_valido_se_ingesta_de_punta_a_punta(
    client: TestClient, auth_headers, db_falsa: MagicMock
) -> None:
    """Sin mockear la ingesta: el .md llega a guardarse como Document con su texto."""
    db_falsa.scalar.return_value = None  # no estaba indexado

    def _flush() -> None:  # la sesión simulada no asigna el id como lo haría la base
        db_falsa.add.call_args.args[0].id = uuid4()

    db_falsa.flush.side_effect = _flush

    respuesta = _subir(client, auth_headers, "manual.md", MD, "text/markdown")

    assert respuesta.status_code == 201
    documento = db_falsa.add.call_args.args[0]
    assert documento.filename == "manual.md"
    assert "Para reiniciar mantené presionado el botón." in documento.content
    db_falsa.commit.assert_called_once()
