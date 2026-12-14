import logging
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from app.config import settings
from app.database import get_db
from app.main import app
from app.services.embeddings import EmbeddingError


def test_health_ok(client: TestClient) -> None:
    """GET /health responde 200 con el estado esperado."""
    respuesta = client.get("/health")

    assert respuesta.status_code == 200
    assert respuesta.json() == {"status": "ok", "database": "connected"}


def test_health_consulta_la_base(client: TestClient, db_falsa: MagicMock) -> None:
    """GET /health ejecuta una consulta sobre la sesión de base de datos."""
    client.get("/health")

    db_falsa.execute.assert_called_once()


def test_lifespan_precarga_modelo_cuando_esta_habilitado(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Con PRECARGAR_MODELO=true, lifespan invoca la precarga y loguea modelo y tiempo."""
    monkeypatch.setattr("app.main.init_db", MagicMock())
    monkeypatch.setattr(settings, "sync_intervalo_minutos", 0)
    monkeypatch.setattr(settings, "repos_por_cliente", {})
    monkeypatch.setattr(settings, "precargar_modelo", True)
    monkeypatch.setattr(settings, "embedding_model", "intfloat/multilingual-e5-small")

    mock_precargar = MagicMock(return_value=1.2)
    monkeypatch.setattr("app.main.precargar_modelo", mock_precargar)

    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        with caplog.at_level(logging.INFO, logger="app.main"):
            with TestClient(app) as tc:
                respuesta = tc.get("/health")
    finally:
        app.dependency_overrides.clear()

    assert respuesta.status_code == 200
    mock_precargar.assert_called_once_with()
    assert any(
        record.levelno == logging.INFO
        and "intfloat/multilingual-e5-small" in record.getMessage()
        and "1.2 s" in record.getMessage()
        for record in caplog.records
    )


def test_lifespan_no_precarga_cuando_precargar_modelo_es_false(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Con PRECARGAR_MODELO=false, lifespan no llama a la precarga y deja un log INFO."""
    monkeypatch.setattr("app.main.init_db", MagicMock())
    monkeypatch.setattr(settings, "sync_intervalo_minutos", 0)
    monkeypatch.setattr(settings, "repos_por_cliente", {})
    monkeypatch.setattr(settings, "precargar_modelo", False)

    mock_precargar = MagicMock()
    monkeypatch.setattr("app.main.precargar_modelo", mock_precargar)

    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        with caplog.at_level(logging.INFO, logger="app.main"):
            with TestClient(app) as tc:
                respuesta = tc.get("/health")
    finally:
        app.dependency_overrides.clear()

    assert respuesta.status_code == 200
    mock_precargar.assert_not_called()
    assert any(
        record.levelno == logging.INFO
        and "PRECARGAR_MODELO=false" in record.getMessage()
        for record in caplog.records
    )


def test_lifespan_loguea_info_sin_precargar_con_provider_fake(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Con EMBEDDING_PROVIDER=fake y PRECARGAR_MODELO=true, no carga el modelo y deja log INFO."""
    monkeypatch.setattr("app.main.init_db", MagicMock())
    monkeypatch.setattr(settings, "sync_intervalo_minutos", 0)
    monkeypatch.setattr(settings, "repos_por_cliente", {})
    monkeypatch.setattr(settings, "precargar_modelo", True)
    monkeypatch.setattr(settings, "embedding_provider", "fake")

    mock_load = MagicMock()
    monkeypatch.setattr(
        "app.services.embeddings._load_sentence_transformer", mock_load
    )

    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        with caplog.at_level(logging.INFO, logger="app.main"):
            with TestClient(app) as tc:
                respuesta = tc.get("/health")
    finally:
        app.dependency_overrides.clear()

    assert respuesta.status_code == 200
    mock_load.assert_not_called()
    assert any(
        record.levelno == logging.INFO
        and "EMBEDDING_PROVIDER=fake" in record.getMessage()
        for record in caplog.records
    )


def test_lifespan_arranca_igual_si_falla_la_precarga(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Si la precarga lanza una excepción, la API arranca igual y registra un log ERROR."""
    monkeypatch.setattr("app.main.init_db", MagicMock())
    monkeypatch.setattr(settings, "sync_intervalo_minutos", 0)
    monkeypatch.setattr(settings, "repos_por_cliente", {})
    monkeypatch.setattr(settings, "precargar_modelo", True)
    monkeypatch.setattr(settings, "embedding_model", "intfloat/multilingual-e5-small")

    mock_precargar = MagicMock(
        side_effect=EmbeddingError("fallo simulado al precargar")
    )
    monkeypatch.setattr("app.main.precargar_modelo", mock_precargar)

    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        with caplog.at_level(logging.INFO, logger="app.main"):
            with TestClient(app) as tc:
                respuesta = tc.get("/health")
    finally:
        app.dependency_overrides.clear()

    assert respuesta.status_code == 200
    assert respuesta.json() == {"status": "ok", "database": "connected"}
    mock_precargar.assert_called_once_with()

    errores = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errores) == 1
    assert "intfloat/multilingual-e5-small" in errores[0].getMessage()
    assert "fallo simulado al precargar" in errores[0].getMessage()
    assert errores[0].exc_info is None
