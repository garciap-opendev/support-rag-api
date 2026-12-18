"""Funciones auxiliares para generar tokens JWT en los tests del agente."""

import base64
import hashlib
import hmac
import json
import time
from typing import Any

import jwt

JWT_SECRET_TEST = "clave-secreta-de-prueba-para-tests-del-agente-hs256"


def crear_token_jwt(
    cliente_id: Any = "cliente-demo",
    *,
    exp_offset_segundos: int = 1800,
    secret: str = JWT_SECRET_TEST,
    algorithm: str = "HS256",
    incluir_exp: bool = True,
    incluir_cliente_id: bool = True,
) -> str:
    """Genera un JWT HS256 configurable para pruebas."""
    payload: dict[str, Any] = {}
    if incluir_cliente_id:
        payload["clienteId"] = cliente_id
    if incluir_exp:
        payload["exp"] = int(time.time()) + exp_offset_segundos
    return jwt.encode(payload, secret, algorithm=algorithm)


def _b64url(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode("ascii")


def crear_token_estilo_postman(
    cliente_id: str = "cliente-demo",
    *,
    exp_offset_segundos: int = 1800,
    secret: str = JWT_SECRET_TEST,
) -> str:
    """Genera el JWT exactamente igual que el Pre-request Script de la colección Postman."""
    header_json = json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":"))
    ahora = int(time.time())
    payload_json = json.dumps(
        {"clienteId": cliente_id, "exp": ahora + exp_offset_segundos},
        separators=(",", ":"),
    )
    header_b64 = _b64url(header_json.encode("utf-8"))
    body_b64 = _b64url(payload_json.encode("utf-8"))
    signing_input = f"{header_b64}.{body_b64}"
    firma = hmac.new(
        secret.encode("utf-8"),
        signing_input.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return f"{signing_input}.{_b64url(firma)}"
