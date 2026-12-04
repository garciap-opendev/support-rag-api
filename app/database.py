from collections.abc import Generator
import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings
from app.metricas_db import registrar_listeners

# pool_pre_ping: antes de prestar una conexión del pool verifica que siga viva y, si la
# base la cortó (reinicio, idle timeout de Neon), la reemplaza en lugar de dar un 500.
engine = create_engine(settings.database_url, pool_pre_ping=True)
# Cuenta consultas y bytes por request (ver app/metricas_db.py).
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


# Clientes que se cargan al arrancar: (id, nombre). Ver `cargar_clientes_iniciales`.
CLIENTES_INICIALES: tuple[tuple[str, str], ...] = (("omint", "OMINT"),)


def cargar_clientes_iniciales(conn: Connection) -> None:
    """Inserta los clientes iniciales activos; si ya existen no hace nada (idempotente)."""
    for cliente_id, nombre in CLIENTES_INICIALES:
        conn.execute(
            text(
                "INSERT INTO clientes (id, nombre, activo) VALUES (:id, :nombre, true) "
                "ON CONFLICT (id) DO NOTHING"
            ),
            {"id": cliente_id, "nombre": nombre},
        )


logger = logging.getLogger(__name__)

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"

# Migración inicial: el esquema que creaba `create_all` antes de usar Alembic.
REVISION_INICIAL = "0001"
COLUMNAS_INICIALES: dict[str, frozenset[str]] = {
    "clientes": frozenset({"id", "nombre", "activo", "created_at"}),
    "documents": frozenset(
        {
            "id",
            "client_id",
            "filename",
            "file_hash",
            "content",
            "source",
            "repo",
            "path",
            "commit_sha",
            "created_at",
        }
    ),
    "chunks": frozenset(
        {"id", "document_id", "chunk_index", "page_number", "content", "embedding"}
    ),
}
TIPO_EMBEDDING_INICIAL = "vector(384)"


class EsquemaIncompatibleError(RuntimeError):
    """La base tiene tablas creadas sin Alembic que no coinciden con la migración inicial."""


def _config_alembic(conn: Connection) -> Config:
    """Config de Alembic que usa la conexión dada y no toca el logging de la app."""
    config = Config(str(ALEMBIC_INI))
    config.attributes["connection"] = conn
    config.attributes["configurar_logging"] = False
    return config


def problemas_esquema_inicial(conn: Connection) -> list[str]:
    """Diferencias entre las tablas existentes y lo que espera la migración inicial."""
    inspector = inspect(conn)
    problemas: list[str] = []
    for tabla, esperadas in COLUMNAS_INICIALES.items():
        faltan = esperadas - {columna["name"] for columna in inspector.get_columns(tabla)}
        if faltan:
            problemas.append(f"{tabla}: faltan las columnas {', '.join(sorted(faltan))}")

    if not any(
        fk["constrained_columns"] == ["client_id"] and fk["referred_table"] == "clientes"
        for fk in inspector.get_foreign_keys("documents")
    ):
        problemas.append("documents.client_id no tiene clave foránea a clientes.id")

    tipo_embedding = conn.execute(
        text(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding' "
            "AND NOT attisdropped"
        )
    ).scalar()
    if tipo_embedding is not None and tipo_embedding != TIPO_EMBEDDING_INICIAL:
        problemas.append(
            f"chunks.embedding es {tipo_embedding}, se esperaba {TIPO_EMBEDDING_INICIAL}"
        )
    return problemas


def aplicar_migraciones(conn: Connection) -> None:
    """Lleva la base a la última migración (`alembic upgrade head`).

    Una base creada antes de Alembic (con las tablas pero sin `alembic_version`) se marca
    como la migración inicial (`stamp`) si su esquema coincide con ella; si no coincide,
    o si solo están algunas de las tablas, no se toca nada y se lanza un error.
    """
    config = _config_alembic(conn)
    tablas = set(inspect(conn).get_table_names())
    existentes = tablas & COLUMNAS_INICIALES.keys()

    if existentes and "alembic_version" not in tablas:
        if existentes != COLUMNAS_INICIALES.keys():
            faltantes = ", ".join(sorted(COLUMNAS_INICIALES.keys() - existentes))
            raise EsquemaIncompatibleError(
                "La base tiene algunas tablas creadas sin Alembic pero le faltan otras "
                f"({faltantes}). Recreala o corregila a mano antes de arrancar."
            )
        problemas = problemas_esquema_inicial(conn)
        if problemas:
            raise EsquemaIncompatibleError(
                "La base tiene tablas creadas sin Alembic que no coinciden con la "
                f"migración {REVISION_INICIAL}: {'; '.join(problemas)}. "
                "Recreala (por ejemplo, docker compose down -v) o corregila a mano."
            )
        logger.warning(
            "Base existente sin Alembic (tablas sin alembic_version): se marca como la "
            "migración %s (alembic stamp %s) sin modificar las tablas.",
            REVISION_INICIAL,
            REVISION_INICIAL,
        )
        command.stamp(config, REVISION_INICIAL)

    command.upgrade(config, "head")


def init_db() -> None:
    """Aplica las migraciones de Alembic y carga los clientes iniciales."""
    with engine.begin() as conn:
        aplicar_migraciones(conn)
        cargar_clientes_iniciales(conn)
