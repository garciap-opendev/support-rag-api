"""Extracción y validación de tokens JWT Bearer con HS256."""

from typing import Any

import jwt

from app.config import ALLOWED_JWT_ALGORITHMS, settings

WWW_AUTHENTICATE_BEARER: dict[str, str] = {"WWW-Authenticate": "Bearer"}

MENSAJE_TOKEN_FALTANTE = "Se requiere un token Bearer en el header Authorization."
MENSAJE_TOKEN_INVALIDO = "El token de autenticación es inválido."
MENSAJE_TOKEN_EXPIRADO = "El token de autenticación está vencido."


class AuthError(Exception):
    """Error base de autenticación JWT (nunca expone el token ni el secreto)."""


class TokenFaltanteError(AuthError):
    """Falta el header Authorization o el formato/token Bearer está vacío."""

    def __init__(self, mensaje: str = MENSAJE_TOKEN_FALTANTE) -> None:
        super().__init__(mensaje)


class TokenInvalidoError(AuthError):
    """Token mal formado, algoritmo/firma inválidos o payload sin clienteId válido."""

    def __init__(self, mensaje: str = MENSAJE_TOKEN_INVALIDO) -> None:
        super().__init__(mensaje)


class TokenExpiradoError(AuthError):
    """Token con firma válida pero expirado según su claim `exp`."""

    def __init__(self, mensaje: str = MENSAJE_TOKEN_EXPIRADO) -> None:
        super().__init__(mensaje)


def extraer_bearer_token(authorization: str | None) -> str:
    """Extrae `<token>` de un header `Authorization: Bearer <token>`.

    - Sin header, vacío, sin esquema Bearer o sin token -> TokenFaltanteError.
    - Con segmentos extra tras Bearer -> TokenInvalidoError.
    """
    if authorization is None:
        raise TokenFaltanteError()

    partes = authorization.strip().split()
    if not partes or partes[0].lower() != "bearer" or len(partes) == 1:
        raise TokenFaltanteError()
    if len(partes) > 2:
        raise TokenInvalidoError()
    return partes[1]


def decodificar_token_jwt(token: str) -> dict[str, Any]:
    """Verifica algoritmo HS256, firma y expiración (`exp`) y devuelve el payload.

    Rechaza explícitamente `alg: none` y cualquier algoritmo distinto del permitido.
    """
    algoritmo_configurado = settings.jwt_algorithm
    if algoritmo_configurado not in ALLOWED_JWT_ALGORITHMS:
        raise TokenInvalidoError()

    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise TokenInvalidoError() from None

    algoritmo_token = header.get("alg")
    if (
        not isinstance(algoritmo_token, str)
        or algoritmo_token not in ALLOWED_JWT_ALGORITHMS
        or algoritmo_token != algoritmo_configurado
    ):
        raise TokenInvalidoError()

    secreto = settings.jwt_secret.get_secret_value()
    if not secreto.strip():
        raise TokenInvalidoError()

    try:
        payload = jwt.decode(
            token,
            secreto,
            algorithms=[algoritmo_configurado],
            options={
                "require": ["exp"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_aud": False,
            },
        )
    except jwt.ExpiredSignatureError:
        raise TokenExpiradoError() from None
    except jwt.PyJWTError:
        raise TokenInvalidoError() from None

    if not isinstance(payload, dict):
        raise TokenInvalidoError()
    return payload


def extraer_cliente_id_de_payload(payload: dict[str, Any]) -> str:
    """Extrae y valida el claim obligatorio `clienteId` desde el payload del JWT."""
    valor = payload.get("clienteId")
    if not isinstance(valor, str) or not valor.strip():
        raise TokenInvalidoError()
    return valor.strip()


def validar_authorization_bearer(authorization: str | None) -> str:
    """Valida `Authorization: Bearer <token>` y devuelve el `clienteId` del payload."""
    token = extraer_bearer_token(authorization)
    payload = decodificar_token_jwt(token)
    return extraer_cliente_id_de_payload(payload)
