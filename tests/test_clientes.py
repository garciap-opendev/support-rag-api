"""Tabla clientes y validación del clienteId (400 UNKNOWN_CLIENT)."""

from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import Boolean, DateTime, String

from app import database
from app.models import Cliente, Document
from app.services.clientes import ClienteDesconocidoError, obtener_cliente_activo
from app.services.ingestion import IngestionResult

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


def test_init_db_aplica_migraciones_y_despues_carga_clientes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """init_db aplica las migraciones (upgrade head) y después carga los clientes iniciales."""
    orden: list[str] = []
    monkeypatch.setattr(database, "engine", MagicMock())
    monkeypatch.setattr(
        database, "inspect", lambda _conn: MagicMock(get_table_names=lambda: [])
    )
    monkeypatch.setattr(
        database.command, "stamp", lambda _cfg, rev: orden.append(f"stamp {rev}")
    )
    monkeypatch.setattr(
        database.command, "upgrade", lambda _cfg, rev: orden.append(f"upgrade {rev}")
    )
    monkeypatch.setattr(
        database, "cargar_clientes_iniciales", lambda _conn: orden.append("clientes")
    )

    database.init_db()

    assert orden == ["upgrade head", "clientes"]
