"""CLI para crear, actualizar o desactivar usuarios de la plataforma.

Uso:
    docker compose exec api python -m app.scripts.crear_usuario --usuario ana --cliente omint
"""

import argparse
import getpass
import sys

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import Usuario
from app.services.clientes import ClienteDesconocidoError, obtener_cliente_activo
from app.services import usuarios as servicio_usuarios
from app.services.usuarios import (
    MAX_PASSWORD_LEN,
    MIN_PASSWORD_LEN,
    hashear_password,
    normalizar_usuario,
)


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.crear_usuario",
        description="Crea, actualiza o desactiva un usuario asociado a un cliente activo.",
    )
    parser.add_argument(
        "--usuario",
        required=True,
        help="Nombre de usuario (se guarda en minúsculas y sin espacios).",
    )
    parser.add_argument(
        "--cliente",
        default=None,
        help="Identificador del cliente activo en la tabla `clientes` (ej. omint).",
    )
    acciones = parser.add_mutually_exclusive_group()
    acciones.add_argument(
        "--actualizar",
        action="store_true",
        help="Cambia la contraseña de un usuario existente y lo reactiva.",
    )
    acciones.add_argument(
        "--desactivar",
        action="store_true",
        help="Desactiva un usuario existente sin pedir contraseña.",
    )
    return parser


def _pedir_password() -> str:
    """Pide la contraseña dos veces sin eco y valida largo y coincidencia."""
    try:
        clave_1 = getpass.getpass("Contraseña: ")
        clave_2 = getpass.getpass("Repetir contraseña: ")
    except (EOFError, KeyboardInterrupt):
        raise ValueError("Lectura de contraseña cancelada.") from None

    if len(clave_1) < MIN_PASSWORD_LEN:
        raise ValueError(
            f"La contraseña debe tener al menos {MIN_PASSWORD_LEN} caracteres."
        )
    if len(clave_1) > MAX_PASSWORD_LEN:
        raise ValueError(
            f"La contraseña no puede superar los {MAX_PASSWORD_LEN} caracteres."
        )
    if clave_1 != clave_2:
        raise ValueError("Las contraseñas no coinciden.")
    return clave_1


def desactivar_usuario(
    db: Session,
    usuario_limpio: str,
    cliente_limpio: str | None = None,
) -> Usuario:
    """Desactiva un usuario existente sin modificar su contraseña."""
    existente = db.scalar(select(Usuario).where(Usuario.usuario == usuario_limpio))
    if existente is None:
        raise ValueError(f"El usuario '{usuario_limpio}' no existe.")
    if cliente_limpio is not None and existente.cliente_id != cliente_limpio:
        raise ValueError(
            f"El usuario '{usuario_limpio}' no pertenece al cliente '{cliente_limpio}'."
        )
    existente.activo = False
    db.commit()
    return existente


def crear_o_actualizar_usuario(
    db: Session,
    *,
    usuario_limpio: str,
    cliente_limpio: str | None,
    actualizar: bool,
    iteraciones: int | None = None,
) -> Usuario:
    """Valida cliente y existencia, solicita contraseña con `getpass` y persiste el usuario."""
    iter_efectivas = (
        servicio_usuarios.PBKDF2_ITERACIONES if iteraciones is None else iteraciones
    )
    existente = db.scalar(select(Usuario).where(Usuario.usuario == usuario_limpio))

    if actualizar:
        if existente is None:
            raise ValueError(f"El usuario '{usuario_limpio}' no existe.")
        cliente_objetivo = (
            cliente_limpio if cliente_limpio is not None else existente.cliente_id
        )
        obtener_cliente_activo(db, cliente_objetivo)
        clave = _pedir_password()
        existente.password_hash = hashear_password(clave, iteraciones=iter_efectivas)
        existente.cliente_id = cliente_objetivo
        existente.activo = True
        db.commit()
        return existente

    if cliente_limpio is None:
        raise ValueError("--cliente es obligatorio para crear un usuario.")

    obtener_cliente_activo(db, cliente_limpio)
    if existente is not None:
        raise ValueError(
            f"El usuario '{usuario_limpio}' ya existe. "
            "Usá --actualizar para cambiar su contraseña y reactivarlo."
        )

    clave = _pedir_password()
    nuevo = Usuario(
        usuario=usuario_limpio,
        password_hash=hashear_password(clave, iteraciones=iter_efectivas),
        cliente_id=cliente_limpio,
        activo=True,
    )
    db.add(nuevo)
    db.commit()
    return nuevo


def main(argv: list[str] | None = None) -> int:
    """Punto de entrada CLI. Nunca imprime la contraseña ni el hash."""
    args = _construir_parser().parse_args(argv)

    try:
        usuario_limpio = normalizar_usuario(args.usuario)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    cliente_limpio: str | None = None
    if args.cliente is not None:
        cliente_limpio = args.cliente.strip()
        if not cliente_limpio:
            print("Error: --cliente no puede estar vacío.", file=sys.stderr)
            return 1

    if not args.desactivar and not args.actualizar and cliente_limpio is None:
        print("Error: --cliente es obligatorio para crear un usuario.", file=sys.stderr)
        return 1

    db = SessionLocal()
    try:
        if args.desactivar:
            desactivar_usuario(db, usuario_limpio, cliente_limpio=cliente_limpio)
            print(f"Usuario '{usuario_limpio}' desactivado.")
            return 0

        registro = crear_o_actualizar_usuario(
            db,
            usuario_limpio=usuario_limpio,
            cliente_limpio=cliente_limpio,
            actualizar=args.actualizar,
        )
        accion = "actualizado" if args.actualizar else "creado"
        print(f"Usuario '{registro.usuario}' {accion} para el cliente '{registro.cliente_id}'.")
        return 0
    except (ClienteDesconocidoError, ValueError) as exc:
        db.rollback()
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except IntegrityError:
        db.rollback()
        print(
            f"Error: el usuario '{usuario_limpio}' ya existe.",
            file=sys.stderr,
        )
        return 1
    except SQLAlchemyError:
        db.rollback()
        print(
            "Error: no se pudo operar sobre la tabla de usuarios en la base de datos.",
            file=sys.stderr,
        )
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
