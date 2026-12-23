"""Tests unitarios y HTTP para `POST /api/login` y la configuración `LOGIN_HORAS`."""

from datetime import UTC, datetime, timedelta
import logging
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.auth import decodificar_token_jwt
from app.config import JWT_SECRET_MIN_LENGTH, Settings, settings
from app.models import Cliente, Usuario
from app.services import usuarios as servicio_usuarios
from app.services.clientes import ClienteDesconocidoError
from app.services.usuarios import hashear_password

_ITER_TEST = 1_000
_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_VALIDO = "a" * JWT_SECRET_MIN_LENGTH
_BODY_ERROR_ESPERADO = {
    "error": "LOGIN_INVALID",
    "mensaje": "Usuario o contraseña incorrectos.",
}


@pytest.fixture(autouse=True)
def _acelerar_pbkdf2(monkeypatch: pytest.MonkeyPatch) -> None:
    """Usa pocas iteraciones en unitarios de login para no demorar la suite."""
    monkeypatch.setattr(servicio_usuarios, "PBKDF2_ITERACIONES", _ITER_TEST)
    monkeypatch.setattr(servicio_usuarios, "_cache_hash_senuelo", {})


def test_login_200_emite_jwt_valido_y_sirve_en_endpoint_protegido(
    client: TestClient,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Login válido devuelve JWT HS256 con `clienteId` y `exp` según `LOGIN_HORAS`."""
    monkeypatch.setattr(settings, "login_horas", 12)
    db_falsa.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hashear_password("mi-clave-secreta", iteraciones=_ITER_TEST),
        cliente_id="omint",
        activo=True,
    )

    antes = datetime.now(UTC)
    respuesta = client.post(
        "/api/login",
        json={"usuario": "  Ana  ", "password": "mi-clave-secreta"},
    )
    despues = datetime.now(UTC)

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"token", "tipo", "expiraEn", "usuario", "clienteId"}
    assert cuerpo["tipo"] == "Bearer"
    assert cuerpo["expiraEn"] == 12 * 3600
    assert cuerpo["usuario"] == "ana"
    assert cuerpo["clienteId"] == "omint"

    payload = decodificar_token_jwt(cuerpo["token"])
    assert payload["clienteId"] == "omint"
    assert int((antes + timedelta(hours=12)).timestamp()) <= payload["exp"]
    assert payload["exp"] <= int((despues + timedelta(hours=12)).timestamp()) + 1

    db_falsa.execute.return_value.all.return_value = []
    protegida = client.get(
        "/api/documents",
        headers={"Authorization": f"Bearer {cuerpo['token']}"},
    )
    assert protegida.status_code == 200
    assert protegida.json() == []


def test_login_401_mismo_body_para_todos_los_motivos_de_rechazo(
    client: TestClient,
    db_falsa: MagicMock,
) -> None:
    """Usuario inexistente, clave mala, usuario inactivo y cliente inactivo devuelven idéntico 401."""
    hash_clave = hashear_password("clave-correcta", iteraciones=_ITER_TEST)

    # 1. Usuario inexistente
    db_falsa.scalar.return_value = None
    resp_inexistente = client.post(
        "/api/login",
        json={"usuario": "fantasma", "password": "clave-correcta"},
    )

    # 2. Contraseña incorrecta
    db_falsa.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hash_clave,
        cliente_id="omint",
        activo=True,
    )
    resp_clave_mala = client.post(
        "/api/login",
        json={"usuario": "ana", "password": "otra-clave"},
    )

    # 3. Usuario inactivo
    db_falsa.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hash_clave,
        cliente_id="omint",
        activo=False,
    )
    resp_usuario_inactivo = client.post(
        "/api/login",
        json={"usuario": "ana", "password": "clave-correcta"},
    )

    # 4. Cliente inactivo
    db_falsa.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hash_clave,
        cliente_id="viejo",
        activo=True,
    )
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = Cliente(id="viejo", nombre="Viejo", activo=False)
    resp_cliente_inactivo = client.post(
        "/api/login",
        json={"usuario": "ana", "password": "clave-correcta"},
    )

    for resp in (
        resp_inexistente,
        resp_clave_mala,
        resp_usuario_inactivo,
        resp_cliente_inactivo,
    ):
        assert resp.status_code == 401
        assert resp.json() == _BODY_ERROR_ESPERADO


def test_login_401_si_cliente_se_desactiva_entre_autenticar_y_generar_token(
    client: TestClient,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si `generar_token` falla con `ClienteDesconocidoError`, responde el mismo 401 `LOGIN_INVALID`."""
    db_falsa.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hashear_password("clave-correcta", iteraciones=_ITER_TEST),
        cliente_id="omint",
        activo=True,
    )

    def _falla_cliente(*_args: object, **_kwargs: object) -> str:
        raise ClienteDesconocidoError("omint")

    monkeypatch.setattr("app.api.login.generar_token", _falla_cliente)

    respuesta = client.post(
        "/api/login",
        json={"usuario": "ana", "password": "clave-correcta"},
    )

    assert respuesta.status_code == 401
    assert respuesta.json() == _BODY_ERROR_ESPERADO


@pytest.mark.parametrize(
    "body_invalido",
    [
        {},
        {"usuario": "ana"},
        {"password": "mi-clave-123"},
        {"usuario": "", "password": "mi-clave-123"},
        {"usuario": "   ", "password": "mi-clave-123"},
        {"usuario": "ana", "password": ""},
        {"usuario": "a" * 101, "password": "mi-clave-123"},
        {"usuario": "ana", "password": "p" * 201},
        {"usuario": 123, "password": "mi-clave-123"},
        {"usuario": "ana", "password": ["mi-clave-123"]},
        {"usuario": "ana", "password": "mi-clave-123", "extra": "prohibido"},
    ],
)
def test_login_422_body_invalido_o_campos_extra(
    client: TestClient,
    body_invalido: dict[str, object],
) -> None:
    """Rechaza cuerpos incompletos, tipos erróneos, largos excesivos o campos extra con 422."""
    respuesta = client.post("/api/login", json=body_invalido)

    assert respuesta.status_code == 422
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "VALIDATION_ERROR"


def test_login_registra_resultado_y_nunca_expone_password_en_logs(
    client: TestClient,
    db_falsa: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Emite una línea por intento y jamás registra la contraseña, el secreto ni el token."""
    clave_ok = "ClaveUltraSecreta-OK-987!"
    clave_mala = "ClaveUltraSecreta-MALA-654!"
    clave_422 = "ClaveUltraSecreta-422-" + ("x" * 210)
    secreto_jwt = settings.jwt_secret.get_secret_value()

    db_falsa.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hashear_password(clave_ok, iteraciones=_ITER_TEST),
        cliente_id="omint",
        activo=True,
    )

    with caplog.at_level(logging.DEBUG):
        resp_ok = client.post(
            "/api/login",
            json={"usuario": "  Ana  ", "password": clave_ok},
        )
        resp_mal = client.post(
            "/api/login",
            json={"usuario": "Ana", "password": clave_mala},
        )
        resp_422 = client.post(
            "/api/login",
            json={"usuario": "ana", "password": clave_422},
        )

    assert resp_ok.status_code == 200
    assert resp_mal.status_code == 401
    assert resp_422.status_code == 422

    mensajes_login = [
        r.getMessage() for r in caplog.records if r.name == "app.api.login"
    ]
    assert len(mensajes_login) == 2
    assert mensajes_login[0].startswith("Login usuario=ana resultado=ok duracion_ms=")
    assert mensajes_login[1].startswith(
        "Login usuario=ana resultado=invalido duracion_ms="
    )

    token_emitido = resp_ok.json()["token"]
    for sensible in (clave_ok, clave_mala, clave_422, secreto_jwt, token_emitido):
        assert sensible not in caplog.text
    for clave in (clave_ok, clave_mala, clave_422, secreto_jwt):
        assert clave not in resp_ok.text
        assert clave not in resp_mal.text
        assert clave not in resp_422.text


def test_settings_login_horas_default_y_rango(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`LOGIN_HORAS` tiene default 8 y solo acepta enteros entre 1 y 168."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.delenv("LOGIN_HORAS", raising=False)

    assert Settings(_env_file=None).login_horas == 8

    monkeypatch.setenv("LOGIN_HORAS", "1")
    assert Settings(_env_file=None).login_horas == 1

    monkeypatch.setenv("LOGIN_HORAS", "168")
    assert Settings(_env_file=None).login_horas == 168

    for fuera_de_rango in ("0", "-3", "169"):
        monkeypatch.setenv("LOGIN_HORAS", fuera_de_rango)
        with pytest.raises(ValidationError):
            Settings(_env_file=None)
