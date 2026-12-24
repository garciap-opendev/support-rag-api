"""Verifica que todos los errores respondan con `{"error": "CODIGO", "mensaje": "..."}`."""

import logging
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.services.pdf_extractor import PDFWithoutTextError

PDF_FALSO = ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")


def _assert_formato_error(respuesta, status: int, codigo: str) -> dict:
    """Comprueba status, que el cuerpo tenga solo {error, mensaje} y el código esperado."""
    assert respuesta.status_code == status
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == codigo
    assert isinstance(cuerpo["mensaje"], str) and cuerpo["mensaje"]
    return cuerpo


# --- 422 ---------------------------------------------------------------------


def test_422_validacion_indica_el_campo(client: TestClient, auth_headers) -> None:
    """Si `file` llega como texto en vez de archivo -> 422 VALIDATION_ERROR nombrando el campo."""
    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("cliente-demo"),
        data={"file": "no-soy-un-archivo"},
    )

    cuerpo = _assert_formato_error(respuesta, 422, "VALIDATION_ERROR")
    assert "'file'" in cuerpo["mensaje"]


# --- 401 ---------------------------------------------------------------------


def test_401_sin_token(client: TestClient) -> None:
    """POST sin header Authorization -> 401 TOKEN_MISSING con WWW-Authenticate."""
    respuesta = client.post("/api/documents", files={"file": PDF_FALSO})

    _assert_formato_error(respuesta, 401, "TOKEN_MISSING")
    assert respuesta.headers.get("www-authenticate") == "Bearer"


# --- 400 ---------------------------------------------------------------------


def test_400_sin_archivo(client: TestClient, auth_headers) -> None:
    """POST sin archivo -> 400 BAD_REQUEST mencionando .pdf y .md."""
    respuesta = client.post("/api/documents", headers=auth_headers("cliente-demo"))

    cuerpo = _assert_formato_error(respuesta, 400, "BAD_REQUEST")
    assert cuerpo["mensaje"] == "Debe adjuntar un archivo .pdf o .md."


def test_400_archivo_vacio(client: TestClient, auth_headers) -> None:
    """POST con archivo vacío -> 400 EMPTY_FILE."""
    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("cliente-demo"),
        files={"file": ("vacio.pdf", b"", "application/pdf")},
    )

    _assert_formato_error(respuesta, 400, "EMPTY_FILE")


def test_400_pdf_invalido(
    client: TestClient, db_falsa: MagicMock, auth_headers
) -> None:
    """POST con un archivo que no es PDF -> 400 INVALID_PDF."""
    db_falsa.scalar.return_value = None  # documento no indexado previamente

    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("cliente-demo"),
        files={"file": ("notas.pdf", b"esto no es un pdf", "application/pdf")},
    )

    _assert_formato_error(respuesta, 400, "INVALID_PDF")


def test_400_pdf_sin_texto(
    client: TestClient,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    auth_headers,
) -> None:
    """POST con un PDF sin texto extraíble -> 400 PDF_WITHOUT_TEXT (antes era 500)."""
    db_falsa.scalar.return_value = None

    def _sin_texto(_bytes: bytes) -> None:
        raise PDFWithoutTextError("El PDF no contiene texto extraíble.")

    monkeypatch.setattr("app.services.ingestion.extract_text_from_pdf", _sin_texto)

    respuesta = client.post(
        "/api/documents", headers=auth_headers("cliente-demo"), files={"file": PDF_FALSO}
    )

    _assert_formato_error(respuesta, 400, "PDF_WITHOUT_TEXT")
    db_falsa.commit.assert_not_called()


# --- 404 / 405 ---------------------------------------------------------------


def test_404_ruta_inexistente(client: TestClient) -> None:
    """Ruta que no existe -> 404 NOT_FOUND."""
    respuesta = client.get("/no-existe")

    _assert_formato_error(respuesta, 404, "NOT_FOUND")


def test_405_metodo_no_permitido(client: TestClient) -> None:
    """Método no soportado en una ruta existente -> 405 METHOD_NOT_ALLOWED."""
    respuesta = client.put("/api/documents")

    _assert_formato_error(respuesta, 405, "METHOD_NOT_ALLOWED")
    assert "POST" in respuesta.headers.get("allow", "")


# --- 500 ---------------------------------------------------------------------


def test_500_error_no_controlado_no_expone_detalle(
    client: TestClient,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Una excepción no controlada -> 500 INTERNAL_ERROR genérico; el detalle va al log."""
    texto_interno = "conexión rechazada a db-interna:5432 usuario=admin"

    def _explota(*_args, **_kwargs) -> None:
        raise RuntimeError(texto_interno)

    monkeypatch.setattr(db_falsa, "execute", _explota)
    # Sin esto, TestClient re-lanza la excepción en vez de devolver la respuesta del handler.
    cliente_500 = TestClient(app, raise_server_exceptions=False)

    with caplog.at_level(logging.ERROR, logger="app.errors"):
        respuesta = cliente_500.get("/health")

    cuerpo = _assert_formato_error(respuesta, 500, "INTERNAL_ERROR")
    assert texto_interno not in cuerpo["mensaje"]
    assert "RuntimeError" not in respuesta.text

    registros = [r for r in caplog.records if r.name == "app.errors"]
    assert registros, "el error debería quedar registrado en el log"
    assert registros[0].exc_info is not None
    assert texto_interno in str(registros[0].exc_info[1])
