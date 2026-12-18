"""Pruebas de autenticación JWT Bearer del agente."""

import base64
import json
import time

from fastapi.testclient import TestClient
import pytest

from auth import (
    MENSAJE_TOKEN_EXPIRADO,
    MENSAJE_TOKEN_FALTANTE,
    MENSAJE_TOKEN_INVALIDO,
)
from helpers import (
    JWT_SECRET_TEST,
    crear_token_estilo_postman,
    crear_token_jwt,
)


def _body_valido() -> dict[str, object]:
    return {"question": "¿Cómo reinicio el servicio?", "evidenceIds": []}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "   "},
        {"Authorization": "Basic abc123"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer   "},
    ],
)
def test_sin_token_o_esquema_invalido_responde_401_token_missing(
    client: TestClient, headers: dict[str, str]
) -> None:
    resp = client.post("/responder", json=_body_valido(), headers=headers)
    assert resp.status_code == 401
    assert resp.headers.get("WWW-Authenticate") == "Bearer"
    assert resp.json() == {
        "error": "TOKEN_MISSING",
        "mensaje": MENSAJE_TOKEN_FALTANTE,
    }


def test_token_malformado_o_firma_invalida_responde_401_token_invalid(
    client: TestClient,
) -> None:
    for header in [
        "Bearer no-es-un-jwt",
        "Bearer uno dos",
        f"Bearer {crear_token_jwt(secret='otra-clave-distinta-de-al-menos-32-caracteres')}",
    ]:
        resp = client.post(
            "/responder",
            json=_body_valido(),
            headers={"Authorization": header},
        )
        assert resp.status_code == 401
        assert resp.headers.get("WWW-Authenticate") == "Bearer"
        assert resp.json() == {
            "error": "TOKEN_INVALID",
            "mensaje": MENSAJE_TOKEN_INVALIDO,
        }


def test_token_vencido_responde_401_token_expired(client: TestClient) -> None:
    token = crear_token_jwt(exp_offset_segundos=-60)
    resp = client.post(
        "/responder",
        json=_body_valido(),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 401
    assert resp.headers.get("WWW-Authenticate") == "Bearer"
    assert resp.json() == {
        "error": "TOKEN_EXPIRED",
        "mensaje": MENSAJE_TOKEN_EXPIRADO,
    }


def test_token_alg_none_es_rechazado(client: TestClient) -> None:
    header = (
        base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode())
        .rstrip(b"=")
        .decode()
    )
    payload = (
        base64.urlsafe_b64encode(
            json.dumps({"clienteId": "cliente-a", "exp": int(time.time()) + 1800}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    token_none = f"{header}.{payload}."

    resp = client.post(
        "/responder",
        json=_body_valido(),
        headers={"Authorization": f"Bearer {token_none}"},
    )
    assert resp.status_code == 401
    assert resp.json()["error"] == "TOKEN_INVALID"


@pytest.mark.parametrize(
    "token",
    [
        crear_token_jwt(incluir_cliente_id=False),
        crear_token_jwt(cliente_id=""),
        crear_token_jwt(cliente_id="   "),
        crear_token_jwt(cliente_id=123),
        crear_token_jwt(incluir_exp=False),
        crear_token_jwt(cliente_id="cli\nente"),
        crear_token_jwt(cliente_id="cli\x00ente"),
        crear_token_jwt(cliente_id="a" * 101),
    ],
)
def test_claims_invalidos_o_cliente_id_peligroso_responden_401_token_invalid(
    client: TestClient, token: str
) -> None:
    resp = client.post(
        "/responder",
        json=_body_valido(),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 401
    assert resp.json() == {
        "error": "TOKEN_INVALID",
        "mensaje": MENSAJE_TOKEN_INVALIDO,
    }


def test_token_generado_igual_que_postman_es_aceptado(client: TestClient) -> None:
    token_postman = crear_token_estilo_postman(
        cliente_id="cliente-postman",
        exp_offset_segundos=1800,
        secret=JWT_SECRET_TEST,
    )
    resp = client.post(
        "/responder",
        json=_body_valido(),
        headers={"Authorization": f"Bearer {token_postman}"},
    )
    assert resp.status_code == 200
    assert resp.json()["sufficientEvidence"] is False
