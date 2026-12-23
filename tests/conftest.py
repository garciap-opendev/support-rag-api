import os

# URL ficticia: config.py la exige al importar; no se conecta a nada.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://test:test@localhost:5432/test")
# Proveedor liviano por defecto para tests que no ejercitan el modelo real.
os.environ.setdefault("EMBEDDING_PROVIDER", "fake")
# Secreto ficticio solo para tests: config.py lo exige al importar.
os.environ.setdefault("JWT_SECRET", "test-only-jwt-secret-key-with-at-least-32-bytes")

from collections.abc import Callable, Generator  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
import jwt  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.config import DEFAULT_CLIENTES, settings  # noqa: E402
from app.database import (  # noqa: E402
    Base,
    cargar_clientes_iniciales,
    get_db,
)
from app.main import app  # noqa: E402
from app.metricas_db import registrar_listeners  # noqa: E402
from app.models import Cliente  # noqa: E402


def _url_base_integracion() -> str:
    """Devuelve la URL de Postgres para tests de integración (`TEST_DATABASE_URL` o `DATABASE_URL`)."""
    return os.environ.get("TEST_DATABASE_URL") or settings.database_url


def _limpiar_tablas_integracion(engine: Engine) -> None:
    """Vacía los datos de negocio y restaura los clientes iniciales entre tests."""
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE chunks, documents, usuarios, clientes CASCADE"))
        cargar_clientes_iniciales(conn, DEFAULT_CLIENTES)


@pytest.fixture(autouse=True)
def _desactivar_filtros_pregunta_por_defecto(monkeypatch: pytest.MonkeyPatch) -> None:
    """Apaga los filtros de pregunta en tests existentes; los tests nuevos los encienden explícitamente."""
    monkeypatch.setattr(settings, "filtro_sin_sentido", False)
    monkeypatch.setattr(settings, "filtro_lexico", False)


@pytest.fixture
def auth_headers() -> Callable[..., dict[str, str]]:
    """Genera un header `Authorization: Bearer <token>` válido para tests HTTP."""

    def _crear(cliente_id: str = "omint", minutos: int = 15) -> dict[str, str]:
        token = jwt.encode(
            {
                "clienteId": cliente_id,
                "exp": int((datetime.now(UTC) + timedelta(minutes=minutos)).timestamp()),
            },
            settings.jwt_secret.get_secret_value(),
            algorithm=settings.jwt_algorithm,
        )
        return {"Authorization": f"Bearer {token}"}

    return _crear


@pytest.fixture
def db_falsa() -> MagicMock:
    """Sesión de base de datos simulada.

    `db.get(Cliente, id)` devuelve un cliente activo con ese id, así cualquier
    clienteId de los tests pasa la validación de clientes salvo que el test lo cambie.
    """
    db = MagicMock()
    db.get.side_effect = lambda _modelo, cliente_id: Cliente(
        id=cliente_id, nombre=cliente_id, activo=True
    )
    return db


@pytest.fixture
def client(db_falsa: MagicMock) -> Generator[TestClient, None, None]:
    """Cliente de pruebas que usa la sesión simulada en lugar de la real."""
    app.dependency_overrides[get_db] = lambda: db_falsa
    # Sin "with": así no corre el lifespan ni init_db.
    yield TestClient(app)
    # Limpia los reemplazos para no afectar otros tests.
    app.dependency_overrides.clear()


@pytest.fixture(scope="session")
def engine_integracion() -> Generator[Engine, None, None]:
    """Engine real contra PostgreSQL + pgvector con las tablas creadas por `create_all`.

    Solo se inicializa en tests que solicitan fixtures de integración (no afecta unitarios).
    """
    engine = create_engine(_url_base_integracion(), pool_pre_ping=True)
    registrar_listeners(engine)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            Base.metadata.create_all(conn)
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_integracion(engine_integracion: Engine) -> Generator[Session, None, None]:
    """Sesión SQLAlchemy real contra Postgres, con tablas limpias antes y después de cada test."""
    _limpiar_tablas_integracion(engine_integracion)
    session_factory = sessionmaker(
        bind=engine_integracion, autocommit=False, autoflush=False
    )
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
        _limpiar_tablas_integracion(engine_integracion)


@pytest.fixture
def client_integracion(
    engine_integracion: Engine,
    db_integracion: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None, None]:
    """TestClient HTTP conectado a PostgreSQL real con embeddings deterministas (`fake`)."""
    del db_integracion  # garantiza limpieza y clientes iniciales antes y después del test
    monkeypatch.setattr(settings, "embedding_provider", "fake")
    session_factory = sessionmaker(
        bind=engine_integracion, autocommit=False, autoflush=False
    )

    def _get_db_integracion() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _get_db_integracion
    try:
        # Sin "with": las tablas ya se crearon en engine_integracion (evita usar app.database.engine).
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def crear_cliente(db_integracion: Session) -> Callable[..., Cliente]:
    """Inserta un cliente en la base real de integración y hace commit."""

    def _crear(
        cliente_id: str, nombre: str | None = None, activo: bool = True
    ) -> Cliente:
        cliente = Cliente(id=cliente_id, nombre=nombre or cliente_id, activo=activo)
        db_integracion.add(cliente)
        db_integracion.commit()
        return cliente

    return _crear
