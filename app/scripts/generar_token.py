"""CLI para generar un JWT HS256 válido para un cliente activo en la base.

Uso:
    docker compose exec -T api python -m app.scripts.generar_token --cliente omint --horas 8
"""

import argparse
from datetime import UTC, datetime, timedelta
import sys

import jwt
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.services.clientes import ClienteDesconocidoError, obtener_cliente_activo

HORAS_DEFAULT = 8
HORAS_MIN = 1
HORAS_MAX = 168


def validar_horas(horas: int) -> int:
    """Valida que la vigencia del token sea un entero entre 1 y 168 horas (7 días)."""
    if isinstance(horas, bool) or not isinstance(horas, int):
        raise ValueError(
            f"--horas debe ser un número entero entre {HORAS_MIN} y {HORAS_MAX} (7 días)."
        )
    if horas < HORAS_MIN or horas > HORAS_MAX:
        raise ValueError(
            f"--horas debe estar entre {HORAS_MIN} y {HORAS_MAX} (7 días)."
        )
    return horas


def generar_token(
    db: Session,
    cliente_id: str,
    horas: int = HORAS_DEFAULT,
    *,
    ahora: datetime | None = None,
) -> str:
    """Valida el cliente activo en la base y firma un JWT HS256 con `clienteId` y `exp`."""
    cliente_limpio = cliente_id.strip()
    if not cliente_limpio:
        raise ValueError("--cliente no puede estar vacío.")
    horas_validas = validar_horas(horas)

    obtener_cliente_activo(db, cliente_limpio)

    referencia = datetime.now(UTC) if ahora is None else ahora.astimezone(UTC)
    exp = int((referencia + timedelta(hours=horas_validas)).timestamp())
    return jwt.encode(
        {"clienteId": cliente_limpio, "exp": exp},
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.generar_token",
        description="Genera un JWT HS256 para un cliente activo en la base de datos.",
    )
    parser.add_argument(
        "--cliente",
        required=True,
        help="Identificador del cliente activo en la tabla `clientes` (ej. omint).",
    )
    parser.add_argument(
        "--horas",
        type=int,
        default=HORAS_DEFAULT,
        help=(
            f"Vigencia del token en horas "
            f"(por defecto: {HORAS_DEFAULT}; mínimo: {HORAS_MIN}; máximo: {HORAS_MAX})."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Punto de entrada CLI: imprime solo el JWT en stdout o un error en stderr."""
    args = _construir_parser().parse_args(argv)

    cliente_limpio = args.cliente.strip()
    if not cliente_limpio:
        print("Error: --cliente no puede estar vacío.", file=sys.stderr)
        return 1

    try:
        validar_horas(args.horas)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    db = SessionLocal()
    try:
        token = generar_token(db, cliente_limpio, horas=args.horas)
    except (ClienteDesconocidoError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print(
            "Error: no se pudo consultar la tabla de clientes en la base de datos.",
            file=sys.stderr,
        )
        return 1
    finally:
        db.close()

    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
