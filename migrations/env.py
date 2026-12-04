"""Entorno de Alembic.

- La URL sale de `settings.database_url` y se usa directo en `create_engine`: nunca se
  escribe en `alembic.ini` (y así un `%` en la URL no rompe el ConfigParser).
- Si `init_db` pasa una conexión en `config.attributes["connection"]`, se usa esa (el
  engine de la app, dentro de su transacción) y no se toca la configuración de logging.
"""

from logging.config import fileConfig
from typing import Any

from alembic import context
from pgvector.sqlalchemy import Vector
from sqlalchemy import Connection, create_engine
from sqlalchemy.pool import NullPool

from app import models  # noqa: F401  (registra las tablas en Base.metadata)
from app.config import settings
from app.database import Base

config = context.config

# Desde la línea de comandos se usa el logging de alembic.ini. Desde init_db no: fileConfig
# reemplazaría la configuración de la app (logging.basicConfig en app/main.py).
if config.config_file_name is not None and config.attributes.get("configurar_logging", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def render_item(type_: str, obj: Any, autogen_context: Any) -> str | bool:
    """Escribe los vectores de pgvector como `Vector(dim)` en las migraciones generadas."""
    if type_ == "type" and isinstance(obj, Vector):
        autogen_context.imports.add("from pgvector.sqlalchemy import Vector")
        return f"Vector({obj.dim})"
    return False


def _configurar(**kwargs: Any) -> None:
    context.configure(
        target_metadata=target_metadata,
        compare_type=True,
        render_item=render_item,
        **kwargs,
    )


def run_migrations_offline() -> None:
    """Modo `--sql`: genera el SQL sin conectarse."""
    _configurar(url=settings.database_url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def _correr_con(connection: Connection) -> None:
    _configurar(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Corre las migraciones contra la base."""
    conexion_externa = config.attributes.get("connection")
    if conexion_externa is not None:
        _correr_con(conexion_externa)
        return

    engine = create_engine(settings.database_url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            _correr_con(connection)
            connection.commit()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
