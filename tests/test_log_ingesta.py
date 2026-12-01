"""Verifica el log estructurado de cada ejecución de POST /api/documents."""

import logging
import re
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.config import settings
from app.services.ingestion import IngestionError, IngestionResult
from app.services.pdf_extractor import PageText

_PATRON_DURACION = re.compile(r"duracion_ms=(\d+\.\d{2})")


def _obtener_logs_ingesta(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """Filtra las líneas de resumen emitidas por POST /api/documents."""
    return [
        record
        for record in caplog.records
        if record.name == "app.api.documents"
        and record.getMessage().startswith("Ingesta POST /api/documents ")
    ]


def _extraer_duracion_ms(mensaje: str) -> float:
    """Extrae y valida el campo `duracion_ms` de la línea de log."""
    match = _PATRON_DURACION.search(mensaje)
    assert match is not None, f"Falta duracion_ms en el log: {mensaje}"
    duracion = float(match.group(1))
    assert duracion >= 0.0
    return duracion


def test_log_ingesta_documento_nuevo_201(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un PDF nuevo (201) registra clienteId, archivo, fragmentos, estado=nuevo, codigo=201 y duracion_ms."""
    monkeypatch.setattr(
        "app.api.documents.ingest_pdf_document",
        lambda **_kwargs: IngestionResult(
            document_id=uuid4(), chunks_count=3, already_indexed=False
        ),
    )

    with caplog.at_level(logging.INFO, logger="app.api.documents"):
        respuesta = client.post(
            "/api/documents",
            data={"clienteId": "cliente-demo"},
            files={"file": ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")},
        )

    assert respuesta.status_code == 201
    registros = _obtener_logs_ingesta(caplog)
    assert len(registros) == 1
    assert registros[0].levelno == logging.INFO

    mensaje = registros[0].getMessage()
    assert "clienteId=cliente-demo" in mensaje
    assert "archivo=manual.pdf" in mensaje
    assert "fragmentos=3" in mensaje
    assert "estado=nuevo" in mensaje
    assert "codigo=201" in mensaje
    _extraer_duracion_ms(mensaje)


def test_log_ingesta_documento_duplicado_200(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un PDF duplicado (200) registra estado=duplicado, fragmentos, codigo=200 y duracion_ms."""
    monkeypatch.setattr(
        "app.api.documents.ingest_pdf_document",
        lambda **_kwargs: IngestionResult(
            document_id=uuid4(), chunks_count=5, already_indexed=True
        ),
    )

    with caplog.at_level(logging.INFO, logger="app.api.documents"):
        respuesta = client.post(
            "/api/documents",
            data={"clienteId": "omint"},
            files={"file": ("guia.pdf", b"%PDF-1.4 duplicado", "application/pdf")},
        )

    assert respuesta.status_code == 200
    registros = _obtener_logs_ingesta(caplog)
    assert len(registros) == 1
    assert registros[0].levelno == logging.INFO

    mensaje = registros[0].getMessage()
    assert "clienteId=omint" in mensaje
    assert "archivo=guia.pdf" in mensaje
    assert "fragmentos=5" in mensaje
    assert "estado=duplicado" in mensaje
    assert "codigo=200" in mensaje
    _extraer_duracion_ms(mensaje)


def test_log_ingesta_error_400_sin_cliente_id(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un error 400 sin clienteId registra clienteId=-, fragmentos=0, estado=error y codigo=400."""
    with caplog.at_level(logging.INFO, logger="app.api.documents"):
        respuesta = client.post(
            "/api/documents",
            files={"file": ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")},
        )

    assert respuesta.status_code == 400
    registros = _obtener_logs_ingesta(caplog)
    assert len(registros) == 1
    assert registros[0].levelno == logging.WARNING

    mensaje = registros[0].getMessage()
    assert "clienteId=-" in mensaje
    assert "archivo=manual.pdf" in mensaje
    assert "fragmentos=0" in mensaje
    assert "estado=error" in mensaje
    assert "codigo=400" in mensaje
    _extraer_duracion_ms(mensaje)


def test_log_ingesta_error_413_archivo_muy_grande(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un error 413 registra clienteId, archivo, fragmentos=0, estado=error, codigo=413 y duracion_ms."""
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    contenido_grande = b"0" * (1024 * 1024 + 1)

    with caplog.at_level(logging.INFO, logger="app.api.documents"):
        respuesta = client.post(
            "/api/documents",
            data={"clienteId": "cliente-demo"},
            files={"file": ("grande.pdf", contenido_grande, "application/pdf")},
        )

    assert respuesta.status_code == 413
    registros = _obtener_logs_ingesta(caplog)
    assert len(registros) == 1
    assert registros[0].levelno == logging.WARNING

    mensaje = registros[0].getMessage()
    assert "clienteId=cliente-demo" in mensaje
    assert "archivo=grande.pdf" in mensaje
    assert "fragmentos=0" in mensaje
    assert "estado=error" in mensaje
    assert "codigo=413" in mensaje
    _extraer_duracion_ms(mensaje)


def test_log_ingesta_error_422_validacion(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un error 422 de validación de FastAPI también emite la línea de log con codigo=422."""
    with caplog.at_level(logging.INFO, logger="app.api.documents"):
        respuesta = client.post(
            "/api/documents",
            data={"clienteId": "cliente-demo", "file": "no-soy-un-archivo"},
        )

    assert respuesta.status_code == 422
    registros = _obtener_logs_ingesta(caplog)
    assert len(registros) == 1
    assert registros[0].levelno == logging.WARNING

    mensaje = registros[0].getMessage()
    assert "clienteId=-" in mensaje
    assert "archivo=-" in mensaje
    assert "fragmentos=0" in mensaje
    assert "estado=error" in mensaje
    assert "codigo=422" in mensaje
    _extraer_duracion_ms(mensaje)


def test_log_ingesta_error_500_interno(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un fallo interno (500) emite la línea de resumen con codigo=500, fragmentos=0 y duracion_ms."""

    def _falla(**_kwargs) -> None:
        raise IngestionError("fallo simulado de persistencia")

    monkeypatch.setattr("app.api.documents.ingest_pdf_document", _falla)

    with caplog.at_level(logging.INFO, logger="app.api.documents"):
        respuesta = client.post(
            "/api/documents",
            data={"clienteId": "cliente-demo"},
            files={"file": ("roto.pdf", b"%PDF-1.4 contenido", "application/pdf")},
        )

    assert respuesta.status_code == 500
    registros = _obtener_logs_ingesta(caplog)
    assert len(registros) == 1
    assert registros[0].levelno == logging.ERROR

    mensaje = registros[0].getMessage()
    assert "clienteId=cliente-demo" in mensaje
    assert "archivo=roto.pdf" in mensaje
    assert "fragmentos=0" in mensaje
    assert "estado=error" in mensaje
    assert "codigo=500" in mensaje
    _extraer_duracion_ms(mensaje)


def test_log_ingesta_no_expone_secretos_api_keys_ni_contenido_del_archivo(
    client: TestClient,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Los logs nunca incluyen headers de autorización/API keys ni el texto del documento."""
    db_falsa.scalar.return_value = None
    doc_id = uuid4()

    def _flush() -> None:
        doc = db_falsa.add.call_args.args[0]
        doc.id = doc_id

    db_falsa.flush.side_effect = _flush

    texto_sensible = "CONTRATO_CONFIDENCIAL_SALARIO_999999_SECRETO"
    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [PageText(page_number=1, text=texto_sensible)],
    )

    token_bearer = "sk-live-super-secreto-123456"
    api_key = "x-api-key-privada-987654"
    cookie_token = "session-token-oculto-abc"

    with caplog.at_level(logging.INFO):
        respuesta = client.post(
            "/api/documents",
            headers={
                "Authorization": f"Bearer {token_bearer}",
                "X-API-Key": api_key,
                "Cookie": f"session={cookie_token}",
            },
            data={"clienteId": "cliente-demo"},
            files={"file": ("contrato.pdf", b"%PDF-1.4 contenido privado", "application/pdf")},
        )

    assert respuesta.status_code == 201
    todo_el_log = caplog.text
    assert token_bearer not in todo_el_log
    assert api_key not in todo_el_log
    assert cookie_token not in todo_el_log
    assert texto_sensible not in todo_el_log
    assert "contenido privado" not in todo_el_log


def test_log_ingesta_sanitiza_saltos_de_linea(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Los valores con saltos de línea se sanitizan para mantener una única línea de log."""
    monkeypatch.setattr(
        "app.api.documents.ingest_pdf_document",
        lambda **_kwargs: IngestionResult(
            document_id=uuid4(), chunks_count=1, already_indexed=False
        ),
    )

    with caplog.at_level(logging.INFO, logger="app.api.documents"):
        respuesta = client.post(
            "/api/documents",
            data={"clienteId": "cliente\ninyectado"},
            files={"file": ("manual\r\nfalso.pdf", b"%PDF-1.4 ok", "application/pdf")},
        )

    assert respuesta.status_code == 201
    registros = _obtener_logs_ingesta(caplog)
    assert len(registros) == 1
    mensaje = registros[0].getMessage()
    assert "\n" not in mensaje
    assert "\r" not in mensaje
