"""Obtención del clienteId de la solicitud: único lugar donde se resuelve.

La dependencia `cliente_id_actual` valida el header `Authorization: Bearer <token>`
(JWT HS256), extrae `clienteId` del payload y verifica que el cliente exista y esté
activo en la tabla `clientes`.

`resolver_cliente_id` se mantiene temporalmente para compatibilidad con
`POST /api/documents` hasta su migración en JWT-3.
"""

from fastapi import Depends, Header, status
from sqlalchemy.orm import Session

from app.auth import (
    TokenExpiradoError,
    TokenFaltanteError,
    TokenInvalidoError,
    WWW_AUTHENTICATE_BEARER,
    validar_authorization_bearer,
)
from app.database import get_db
from app.errors import ApiError, ErrorCode
from app.services.clientes import ClienteDesconocidoError, obtener_cliente_activo

MENSAJE_CLIENTE_OBLIGATORIO = "El campo 'clienteId' es obligatorio y no puede estar vacío."


def _validar_cliente_activo(db: Session, cliente_id: str) -> str:
    """Verifica que el cliente exista y esté activo; si no, lanza 400 UNKNOWN_CLIENT."""
    try:
        obtener_cliente_activo(db, cliente_id)
    except ClienteDesconocidoError as exc:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST, ErrorCode.UNKNOWN_CLIENT, str(exc)
        ) from exc
    return cliente_id


def resolver_cliente_id(db: Session, valor: str | None) -> str:
    """Valida el clienteId recibido y lo devuelve sin espacios.

    Sin valor -> 400 BAD_REQUEST. Cliente inexistente o inactivo -> 400 UNKNOWN_CLIENT.
    """
    if valor is None or not valor.strip():
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.BAD_REQUEST,
            MENSAJE_CLIENTE_OBLIGATORIO,
        )
    return _validar_cliente_activo(db, valor.strip())


def resolver_cliente_id_desde_token(
    db: Session, authorization: str | None
) -> str:
    """Valida `Authorization: Bearer <token>` y verifica que `clienteId` esté activo.

    - Sin header o Bearer vacío/ausente -> 401 TOKEN_MISSING (con `WWW-Authenticate: Bearer`)
    - Token mal formado, firma/algoritmo inválido o sin `clienteId` -> 401 TOKEN_INVALID (con `WWW-Authenticate: Bearer`)
    - Token vencido -> 401 TOKEN_EXPIRED (con `WWW-Authenticate: Bearer`)
    - Cliente inexistente o inactivo -> 400 UNKNOWN_CLIENT
    """
    try:
        cliente_id = validar_authorization_bearer(authorization)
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

    return _validar_cliente_activo(db, cliente_id)


def cliente_id_actual(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
) -> str:
    """Dependencia de FastAPI: clienteId validado desde `Authorization: Bearer <token>`."""
    return resolver_cliente_id_desde_token(db, authorization)
