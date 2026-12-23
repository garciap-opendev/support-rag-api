"""Tests de integración de usuarios y `POST /api/login` contra PostgreSQL real."""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app.auth import decodificar_token_jwt
from app.models import Usuario
from app.services.usuarios import hashear_password

pytestmark = pytest.mark.integracion


def test_crear_usuario_real_y_login_contra_postgres(
    client_integracion: TestClient,
    db_integracion: Session,
) -> None:
    """Inserta un usuario real en Postgres, obtiene JWT por `/api/login` y consulta `/api/documents`."""
    usuario = Usuario(
        usuario="ana",
        password_hash=hashear_password("ClaveIntegracion-2026", iteraciones=1_000),
        cliente_id="omint",
        activo=True,
    )
    db_integracion.add(usuario)
    db_integracion.commit()

    resp_login = client_integracion.post(
        "/api/login",
        json={"usuario": "  ANA  ", "password": "ClaveIntegracion-2026"},
    )
    assert resp_login.status_code == 200
    datos = resp_login.json()
    assert datos["usuario"] == "ana"
    assert datos["clienteId"] == "omint"
    assert datos["tipo"] == "Bearer"
    assert decodificar_token_jwt(datos["token"])["clienteId"] == "omint"

    resp_docs = client_integracion.get(
        "/api/documents",
        headers={"Authorization": f"Bearer {datos['token']}"},
    )
    assert resp_docs.status_code == 200
    assert resp_docs.json() == []

    resp_mal = client_integracion.post(
        "/api/login",
        json={"usuario": "ana", "password": "clave-incorrecta"},
    )
    assert resp_mal.status_code == 401
    assert resp_mal.json() == {
        "error": "LOGIN_INVALID",
        "mensaje": "Usuario o contraseña incorrectos.",
    }
