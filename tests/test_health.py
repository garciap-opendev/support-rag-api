from unittest.mock import MagicMock

from fastapi.testclient import TestClient


def test_health_ok(client: TestClient) -> None:
    """GET /health responde 200 con el estado esperado."""
    respuesta = client.get("/health")

    assert respuesta.status_code == 200
    assert respuesta.json() == {"status": "ok", "database": "connected"}


def test_health_consulta_la_base(client: TestClient, db_falsa: MagicMock) -> None:
    """GET /health ejecuta una consulta sobre la sesión de base de datos."""
    client.get("/health")

    db_falsa.execute.assert_called_once()
