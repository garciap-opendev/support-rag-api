"""Verifica el límite de tamaño del archivo subido (413 FILE_TOO_LARGE)."""

from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.config import settings
from app.services.ingestion import IngestionResult

MB = 1024 * 1024


def _pdf_de(tamano: int) -> bytes:
    """Contenido de `tamano` bytes que empieza como PDF (pasa la validación de tipo, #6)."""
    return b"%PDF-" + b"0" * (tamano - len(b"%PDF-"))


@pytest.fixture
def ingesta_falsa(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Reemplaza la ingesta por un mock que devuelve un documento nuevo."""
    mock = MagicMock(
        return_value=IngestionResult(
            document_id=uuid4(), chunks_count=1, already_indexed=False
        )
    )
    monkeypatch.setattr("app.api.documents.ingest_pdf_document", mock)
    return mock


def _subir(client: TestClient, auth_headers, contenido: bytes):
    return client.post(
        "/api/documents",
        headers=auth_headers("cliente-demo"),
        files={"file": ("grande.pdf", contenido, "application/pdf")},
    )


def test_413_archivo_mayor_al_limite(
    client: TestClient, auth_headers, db_falsa: MagicMock, ingesta_falsa: MagicMock
) -> None:
    """MAX_UPLOAD_MB + 1 byte -> 413 FILE_TOO_LARGE y no se ingesta ni se toca la base."""
    contenido = _pdf_de(settings.max_upload_mb * MB + 1)

    respuesta = _subir(client, auth_headers, contenido)

    assert respuesta.status_code == 413
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "FILE_TOO_LARGE"
    assert f"{settings.max_upload_mb} MB" in cuerpo["mensaje"]
    ingesta_falsa.assert_not_called()
    # Solo se consultó el cliente (#16): no se escribió nada en la base.
    assert [nombre for nombre, *_ in db_falsa.method_calls] == ["get"]


def test_archivo_justo_en_el_limite_no_da_413(
    client: TestClient, auth_headers, ingesta_falsa: MagicMock
) -> None:
    """Exactamente MAX_UPLOAD_MB -> se procesa normalmente."""
    contenido = _pdf_de(settings.max_upload_mb * MB)

    respuesta = _subir(client, auth_headers, contenido)

    assert respuesta.status_code == 201
    ingesta_falsa.assert_called_once()
    assert len(ingesta_falsa.call_args.kwargs["file_bytes"]) == len(contenido)


def test_respeta_limite_configurado(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
    ingesta_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con el límite en 1 MB: 1 MB + 1 byte -> 413; 1 MB exacto -> pasa."""
    monkeypatch.setattr(settings, "max_upload_mb", 1)

    respuesta = _subir(client, auth_headers, _pdf_de(MB + 1))
    assert respuesta.status_code == 413
    assert respuesta.json()["error"] == "FILE_TOO_LARGE"
    assert "1 MB" in respuesta.json()["mensaje"]
    ingesta_falsa.assert_not_called()
    # Solo se consultó el cliente (#16): no se escribió nada en la base.
    assert [nombre for nombre, *_ in db_falsa.method_calls] == ["get"]

    respuesta = _subir(client, auth_headers, _pdf_de(MB))
    assert respuesta.status_code == 201
    ingesta_falsa.assert_called_once()


def test_max_upload_mb_por_defecto_y_desde_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """MAX_UPLOAD_MB vale 12 por defecto y se puede cambiar por variable de entorno."""
    from app.config import Settings

    monkeypatch.delenv("MAX_UPLOAD_MB", raising=False)
    assert Settings(_env_file=None).max_upload_mb == 12

    monkeypatch.setenv("MAX_UPLOAD_MB", "5")
    assert Settings(_env_file=None).max_upload_mb == 5


@pytest.mark.parametrize("valor", ["0", "-1"])
def test_max_upload_mb_no_positivo_falla(
    monkeypatch: pytest.MonkeyPatch, valor: str
) -> None:
    """MAX_UPLOAD_MB debe ser > 0: con 0 o negativo, crear Settings falla."""
    from app.config import Settings

    monkeypatch.setenv("MAX_UPLOAD_MB", valor)
    with pytest.raises(ValidationError, match="max_upload_mb"):
        Settings(_env_file=None)
