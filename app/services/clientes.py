"""Validación de clientes contra la tabla `clientes`.

`obtener_cliente_activo` no depende de HTTP: la usa POST /api/documents y la puede
reusar cualquier otra capa (por ejemplo, validar el clienteId de un JWT).
"""

from sqlalchemy.orm import Session

from app.models import Cliente


class ClienteDesconocidoError(Exception):
    """El cliente no existe en la tabla `clientes` o está inactivo."""

    def __init__(self, cliente_id: str) -> None:
        super().__init__(f"El cliente '{cliente_id}' no existe o está inactivo.")
        self.cliente_id = cliente_id


def obtener_cliente_activo(db: Session, cliente_id: str) -> Cliente:
    """Devuelve el cliente si existe y está activo; si no, lanza ClienteDesconocidoError."""
    cliente = db.get(Cliente, cliente_id)
    if cliente is None or not cliente.activo:
        raise ClienteDesconocidoError(cliente_id)
    return cliente
