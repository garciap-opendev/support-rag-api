from collections.abc import Generator, Sequence

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import DEFAULT_CLIENTES, settings
from app.metricas_db import registrar_listeners

# pool_pre_ping: antes de prestar una conexión del pool verifica que siga viva y, si la
# base la cortó (reinicio, idle timeout de Neon), la reemplaza en lugar de dar un 500.
engine = create_engine(settings.database_url, pool_pre_ping=True)
# Cuenta consultas y tráfico en MB por request (ver app/metricas_db.py).
registrar_listeners(engine)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


class Base(DeclarativeBase):
    """Base class for SQLAlchemy ORM models."""


def get_db() -> Generator[Session, None, None]:
    """Provide a database session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Default histórico (mantenido por compatibilidad); en runtime se usa `settings.clientes`.
CLIENTES_INICIALES: tuple[tuple[str, str], ...] = DEFAULT_CLIENTES


def cargar_clientes_iniciales(
    conn: Connection,
    clientes: Sequence[tuple[str, str]] | None = None,
) -> None:
    """Inserta los clientes configurados activos; si ya existen no hace nada (idempotente)."""
    lista_clientes = settings.clientes if clientes is None else clientes
    for cliente_id, nombre in lista_clientes:
        conn.execute(
            text(
                "INSERT INTO clientes (id, nombre, activo) VALUES (:id, :nombre, true) "
                "ON CONFLICT (id) DO NOTHING"
            ),
            {"id": cliente_id, "nombre": nombre},
        )


def init_db() -> None:
    """Enable pgvector extension, create database tables and load initial clients."""
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        cargar_clientes_iniciales(conn)
