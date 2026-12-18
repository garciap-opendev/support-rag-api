"""Validación de tokens JWT Bearer con HS256 para el servicio agente."""

from typing import Any

from fastapi import Header, status
import jwt

from config import ALLOWED_JWT_ALGORITHMS, settings
from errores import ApiError, ErrorCode

WWW_AUTHENTICATE_BEARER: dict[str, str] = {"WWW-Authenticate": "Bearer"}

MENSAJE_TOKEN_FALTANTE = "Se requiere un token Bearer en el header Authorization."
MENSAJE_TOKEN_INVALIDO = "El token de autenticación es inválido."
MENSAJE_TOKEN_EXPIRADO = "El token de autenticación está vencido."

MAX_CLIENTE_ID_LEN = 100


class AuthError(Exception):
    """Error base de autenticación JWT (nunca expone el token ni el secreto)."""


class TokenFaltanteError(AuthError):
    """Falta el header Authorization o el esquema/token Bearer está vacío."""

    def __init__(self, mensaje: str = MENSAJE_TOKEN_FALTANTE) -> None:
        super().__init__(mensaje)


class TokenInvalidoError(AuthError):
    """Token mal formado, algoritmo/firma inválidos o claim `clienteId` inválido."""

    def __init__(self, mensaje: str = MENSAJE_TOKEN_INVALIDO) -> None:
        super().__init__(mensaje)


class TokenExpiradoError(AuthError):
    """Token con firma válida pero vencido según `exp`."""

    def __init__(self, mensaje: str = MENSAJE_TOKEN_EXPIRADO) -> None:
        super().__init__(mensaje)


def tiene_caracteres_control(texto: str) -> bool:
    """Indica si el texto contiene caracteres de control ASCII o C1."""
    return any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in texto)


def validar_cliente_id(valor: Any) -> str:
    """Valida que `clienteId` sea texto no vacío, sin caracteres de control y <= 100 chars."""
    if not isinstance(valor, str) or tiene_caracteres_control(valor):
        raise TokenInvalidoError()
    limpio = valor.strip()
    if not limpio or len(limpio) > MAX_CLIENTE_ID_LEN:
        raise TokenInvalidoError()
    return limpio


def extraer_bearer_token(authorization: str | None) -> str:
    """Extrae `<token>` de un header `Authorization: Bearer <token>`."""
    if authorization is None:
        raise TokenFaltanteError()

    partes = authorization.strip().split()
    if not partes or partes[0].lower() != "bearer" or len(partes) == 1:
        raise TokenFaltanteError()
    if len(partes) > 2:
        raise TokenInvalidoError()
    return partes[1]


def decodificar_token_jwt(
    token: str,
    *,
    jwt_secret: str | None = None,
    jwt_algorithm: str | None = None,
) -> dict[str, Any]:
    """Verifica algoritmo HS256, firma y expiración (`exp`) y devuelve el payload."""
    algoritmo_configurado = (
        settings.jwt_algorithm if jwt_algorithm is None else jwt_algorithm
    )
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

    secreto = (
        settings.jwt_secret.get_secret_value() if jwt_secret is None else jwt_secret
    )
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
    return validar_cliente_id(payload.get("clienteId"))


def validar_authorization_bearer(
    authorization: str | None,
    *,
    jwt_secret: str | None = None,
    jwt_algorithm: str | None = None,
) -> str:
    """Valida `Authorization: Bearer <token>` y devuelve el `clienteId`."""
    token = extraer_bearer_token(authorization)
    payload = decodificar_token_jwt(
        token, jwt_secret=jwt_secret, jwt_algorithm=jwt_algorithm
    )
    return extraer_cliente_id_de_payload(payload)


def cliente_id_actual(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> str:
    """Dependencia de FastAPI que resuelve `clienteId` o responde 401 con `{error, mensaje}`."""
    try:
        return validar_authorization_bearer(authorization)
    except TokenFaltanteError as exc:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            ErrorCode.TOKEN_MISSING,
            str(exc),
            headers=WWW_AUTHENTICATE_BEARER,
        ) from None
    except TokenExpiradoError as exc:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            ErrorCode.TOKEN_EXPIRED,
            str(exc),
            headers=WWW_AUTHENTICATE_BEARER,
        ) from None
    except TokenInvalidoError as exc:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            ErrorCode.TOKEN_INVALID,
            str(exc),
            headers=WWW_AUTHENTICATE_BEARER,
        ) from None
