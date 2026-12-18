"""Tabla clientes y validación del clienteId (400 UNKNOWN_CLIENT)."""

from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy import Boolean, DateTime, String, create_engine, text

from app import database
from app.config import JWT_SECRET_MIN_LENGTH, MAX_CLIENTE_ID_LEN, Settings, settings
from app.models import Cliente, Document
from app.services.clientes import ClienteDesconocidoError, obtener_cliente_activo
from app.services.ingestion import IngestionResult

_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_VALIDO = "a" * JWT_SECRET_MIN_LENGTH

PDF_FALSO = ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")


@pytest.fixture
def ingesta_falsa(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Reemplaza la ingesta por un mock que devuelve un documento nuevo."""
    mock = MagicMock(
        return_value=IngestionResult(document_id=uuid4(), chunks_count=1, already_indexed=False)
    )
    monkeypatch.setattr("app.api.documents.ingest_pdf_document", mock)
    return mock


def _subir(client: TestClient, auth_headers, cliente_id: str):
    return client.post(
        "/api/documents",
        headers=auth_headers(cliente_id),
        files={"file": PDF_FALSO},
    )


def _assert_unknown_client(respuesta, cliente_id: str) -> None:
    assert respuesta.status_code == 400
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "UNKNOWN_CLIENT"
    assert cuerpo["mensaje"] == f"El cliente '{cliente_id}' no existe o está inactivo."


# --- POST /api/documents -------------------------------------------------------


def test_cliente_desconocido_400_y_no_ingesta(
    client: TestClient, auth_headers, db_falsa: MagicMock, ingesta_falsa: MagicMock
) -> None:
    """clienteId que no está en `clientes` -> 400 UNKNOWN_CLIENT, sin ingesta ni escrituras."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = None

    respuesta = _subir(client, auth_headers, "omimt")

    _assert_unknown_client(respuesta, "omimt")
    ingesta_falsa.assert_not_called()
    db_falsa.get.assert_called_once_with(Cliente, "omimt")
    assert [nombre for nombre, *_ in db_falsa.method_calls] == ["get"]


def test_cliente_inactivo_400(
    client: TestClient, auth_headers, db_falsa: MagicMock, ingesta_falsa: MagicMock
) -> None:
    """Cliente existente pero inactivo -> 400 UNKNOWN_CLIENT."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = Cliente(id="viejo", nombre="Viejo", activo=False)

    respuesta = _subir(client, auth_headers, "viejo")

    _assert_unknown_client(respuesta, "viejo")
    ingesta_falsa.assert_not_called()


def test_cliente_activo_pasa_a_la_ingesta(
    client: TestClient, auth_headers, db_falsa: MagicMock, ingesta_falsa: MagicMock
) -> None:
    """omint activo -> pasa la validación y llega a la ingesta con ese client_id."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)

    respuesta = _subir(client, auth_headers, " omint ")

    assert respuesta.status_code == 201
    db_falsa.get.assert_called_once_with(Cliente, "omint")
    ingesta_falsa.assert_called_once()
    assert ingesta_falsa.call_args.kwargs["client_id"] == "omint"


def test_cliente_desconocido_se_valida_antes_que_el_archivo(
    client: TestClient, auth_headers, db_falsa: MagicMock
) -> None:
    """Token de cliente inexistente sin archivo -> 400 UNKNOWN_CLIENT (orden: token -> cliente -> archivo)."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = None

    respuesta = client.post("/api/documents", headers=auth_headers("no-existe"))

    _assert_unknown_client(respuesta, "no-existe")
    db_falsa.get.assert_called_once_with(Cliente, "no-existe")


# --- Servicio reutilizable -------------------------------------------------------


def test_obtener_cliente_activo_devuelve_el_cliente() -> None:
    cliente = Cliente(id="omint", nombre="OMINT", activo=True)
    db = MagicMock()
    db.get.return_value = cliente

    assert obtener_cliente_activo(db, "omint") is cliente
    db.get.assert_called_once_with(Cliente, "omint")


@pytest.mark.parametrize(
    "encontrado", [None, Cliente(id="viejo", nombre="Viejo", activo=False)]
)
def test_obtener_cliente_activo_rechaza_desconocido_o_inactivo(encontrado) -> None:
    db = MagicMock()
    db.get.return_value = encontrado

    with pytest.raises(ClienteDesconocidoError) as error:
        obtener_cliente_activo(db, "viejo")

    assert error.value.cliente_id == "viejo"


# --- Modelo y carga inicial ----------------------------------------------------------


def test_modelo_cliente_y_fk_de_documents() -> None:
    """clientes(id, nombre, activo, created_at) y documents.client_id -> clientes.id."""
    columnas = Cliente.__table__.columns
    assert Cliente.__tablename__ == "clientes"
    assert columnas["id"].primary_key and isinstance(columnas["id"].type, String)
    assert isinstance(columnas["nombre"].type, String) and not columnas["nombre"].nullable
    assert isinstance(columnas["activo"].type, Boolean) and not columnas["activo"].nullable
    assert columnas["activo"].server_default is not None
    assert isinstance(columnas["created_at"].type, DateTime)
    assert columnas["created_at"].server_default is not None

    fks = list(Document.__table__.columns["client_id"].foreign_keys)
    assert [fk.target_fullname for fk in fks] == ["clientes.id"]


def test_carga_inicial_inserta_omint_de_forma_idempotente() -> None:
    """La carga inicial inserta omint (OMINT, activo) con ON CONFLICT DO NOTHING."""
    conn = MagicMock()

    database.cargar_clientes_iniciales(conn)

    assert ("omint", "OMINT") in database.CLIENTES_INICIALES
    sentencias = [str(c.args[0]) for c in conn.execute.call_args_list]
    parametros = [c.args[1] for c in conn.execute.call_args_list]
    assert all("ON CONFLICT (id) DO NOTHING" in s for s in sentencias)
    assert all("true" in s for s in sentencias)
    assert {"id": "omint", "nombre": "OMINT"} in parametros


def test_init_db_carga_clientes_despues_de_create_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """init_db crea las tablas y después carga los clientes iniciales."""
    orden: list[str] = []
    monkeypatch.setattr(database, "engine", MagicMock())
    monkeypatch.setattr(
        database.Base.metadata, "create_all", lambda **_: orden.append("create_all")
    )
    monkeypatch.setattr(
        database, "cargar_clientes_iniciales", lambda _conn: orden.append("clientes")
    )

    database.init_db()

    assert orden == ["create_all", "clientes"]


# --- Configuración CLIENTES y carga inicial configurable ----------------------------


def test_settings_clientes_default_es_omint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin CLIENTES en el entorno, el default sigue siendo omint:OMINT."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.delenv("CLIENTES", raising=False)

    cfg = Settings(_env_file=None)

    assert cfg.clientes == (("omint", "OMINT"),)


def test_settings_clientes_acepta_varios_y_recorta_espacios(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLIENTES admite varios clientes, espacios alrededor de separadores y ':' en el nombre."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.setenv(
        "CLIENTES",
        " omint : OMINT , demo : Cliente Demo , acme-1 : ACME: Mesa de ayuda ",
    )

    cfg = Settings(_env_file=None)

    assert cfg.clientes == (
        ("omint", "OMINT"),
        ("demo", "Cliente Demo"),
        ("acme-1", "ACME: Mesa de ayuda"),
    )


@pytest.mark.parametrize(
    "valor_invalido",
    [
        "",
        "   ",
        ",",
        "omint:OMINT,",
        ",omint:OMINT",
        "omint:OMINT,,demo:Demo",
        "omint",
        ":OMINT",
        "   :OMINT",
        "omint:",
        "omint:   ",
        "cli\nente:Malo",
        "cli\tente:Malo",
        "cli\x1fente:Malo",
        "omint:OMINT\n",
        "mi cliente:Nombre",
        f"{'a' * (MAX_CLIENTE_ID_LEN + 1)}:Muy Largo",
    ],
)
def test_settings_clientes_rechaza_formatos_invalidos(
    monkeypatch: pytest.MonkeyPatch, valor_invalido: str
) -> None:
    """CLIENTES inválido frena el arranque con ValidationError claro."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.setenv("CLIENTES", valor_invalido)

    with pytest.raises(ValidationError, match="CLIENTES"):
        Settings(_env_file=None)


def test_settings_clientes_rechaza_byte_nulo_en_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLIENTES pasado por código rechaza bytes nulos en el id."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.delenv("CLIENTES", raising=False)

    with pytest.raises(ValidationError, match="CLIENTES"):
        Settings(_env_file=None, clientes="cli\x00ente:Malo")


@pytest.mark.parametrize(
    "valor_duplicado",
    [
        "omint:OMINT,omint:Otro",
        "omint:OMINT,OMINT:Otro",
        " omint : OMINT , omint : Duplicado ",
    ],
)
def test_settings_clientes_rechaza_duplicados(
    monkeypatch: pytest.MonkeyPatch, valor_duplicado: str
) -> None:
    """CLIENTES rechaza ids repetidos (con o sin cambio de mayúsculas)."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.setenv("CLIENTES", valor_duplicado)

    with pytest.raises(ValidationError, match="duplicado"):
        Settings(_env_file=None)


def test_cargar_clientes_iniciales_varios_clientes_idempotente_y_sin_borrar_otros(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inserta varios clientes configurados de forma idempotente sin tocar clientes previos."""
    monkeypatch.setattr(
        settings,
        "clientes",
        (("omint", "OMINT"), ("demo", "Cliente Demo")),
    )
    engine_sqlite = create_engine("sqlite:///:memory:")
    try:
        with engine_sqlite.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE clientes ("
                    "id TEXT PRIMARY KEY, "
                    "nombre TEXT NOT NULL, "
                    "activo BOOLEAN NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO clientes (id, nombre, activo) "
                    "VALUES ('existente', 'Cliente Existente', 0)"
                )
            )

            database.cargar_clientes_iniciales(conn)
            database.cargar_clientes_iniciales(conn)

            filas = conn.execute(
                text("SELECT id, nombre, activo FROM clientes ORDER BY id")
            ).fetchall()

        assert [(f[0], f[1], bool(f[2])) for f in filas] == [
            ("demo", "Cliente Demo", True),
            ("existente", "Cliente Existente", False),
            ("omint", "OMINT", True),
        ]
    finally:
        engine_sqlite.dispose()
