"""Obtención del clienteId de la solicitud: único lugar donde se resuelve.

Hoy el clienteId llega como parámetro y se valida contra la tabla `clientes`.
Cuando llegue el JWT, solo cambia este módulo (se lee del token en lugar del parámetro).
"""

from fastapi import Depends, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.errors import ApiError, ErrorCode
from app.services.clientes import ClienteDesconocidoError, obtener_cliente_activo

MENSAJE_CLIENTE_OBLIGATORIO = "El campo 'clienteId' es obligatorio y no puede estar vacío."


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
    cliente_id = valor.strip()
    try:
        obtener_cliente_activo(db, cliente_id)
    except ClienteDesconocidoError as exc:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST, ErrorCode.UNKNOWN_CLIENT, str(exc)
        ) from exc
    return cliente_id


def cliente_id_actual(
    clienteId: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> str:
    """Dependencia de FastAPI: clienteId validado de la solicitud (hoy, del query string)."""
    return resolver_cliente_id(db, clienteId)
