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

from app.config import settings  # noqa: E402
from app.database import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Cliente  # noqa: E402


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
