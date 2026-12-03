"""Listar y borrar documentos de un cliente (#22)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import jwt
import pytest
from sqlalchemy.sql.dml import Delete

from app.api.cliente_actual import resolver_cliente_id
from app.config import settings
from app.errors import ApiError
from app.models import Chunk, Cliente, Document
from app.services.documentos import DocumentoNoEncontradoError, borrar_documento

PDF = b"%PDF-1.4 contenido"


def _auth_headers(cliente_id: str) -> dict[str, str]:
    token = jwt.encode(
        {
            "clienteId": cliente_id,
            "exp": int((datetime.now(UTC) + timedelta(minutes=15)).timestamp()),
        },
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def cliente_activo(db_falsa: MagicMock) -> MagicMock:
    """Explícito: `db.get(Cliente, id)` devuelve un cliente activo con ese id."""
    db_falsa.get.side_effect = lambda _modelo, cliente_id: Cliente(
        id=cliente_id, nombre=cliente_id, activo=True
    )
    return db_falsa


def _cliente_desconocido(db: MagicMock) -> None:
    db.get.side_effect = None
    db.get.return_value = None


def _assert_error(respuesta, status: int, codigo: str) -> dict:
    assert respuesta.status_code == status
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == codigo
    return cuerpo


def _deletes(db: MagicMock) -> list[Delete]:
    return [c.args[0] for c in db.execute.call_args_list if isinstance(c.args[0], Delete)]


# --- GET /api/documents ---------------------------------------------------------------


def test_listar_devuelve_documentos_del_cliente(
    client: TestClient, cliente_activo: MagicMock
) -> None:
    nuevo, viejo = uuid4(), uuid4()
    cliente_activo.execute.return_value.all.return_value = [
        (nuevo, "nuevo.md", "b" * 64, "upload", 2, datetime(2026, 12, 2, tzinfo=UTC)),
        (viejo, "viejo.pdf", "a" * 64, "upload", 5, datetime(2026, 12, 1, tzinfo=UTC)),
    ]

    respuesta = client.get("/api/documents", headers=_auth_headers(" omint "))

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert [d["id"] for d in cuerpo] == [str(nuevo), str(viejo)]
    assert cuerpo[0] == {
        "id": str(nuevo),
        "filename": "nuevo.md",
        "fileHash": "b" * 64,
        "source": "upload",
        "chunksCount": 2,
        "createdAt": "2026-12-02T00:00:00Z",
    }
    cliente_activo.get.assert_called_once_with(Cliente, "omint")


def test_listar_consulta_filtra_por_cliente_ordena_y_no_trae_content(
    client: TestClient, cliente_activo: MagicMock
) -> None:
    cliente_activo.execute.return_value.all.return_value = []

    client.get("/api/documents", headers=_auth_headers("omint"))

    consulta = cliente_activo.execute.call_args.args[0]
    sql = str(consulta.compile(compile_kwargs={"literal_binds": True}))
    assert "documents.client_id = 'omint'" in sql
    assert "ORDER BY documents.created_at DESC" in sql
    assert "count(chunks.id)" in sql
    assert "documents.content" not in sql
    assert "embedding" not in sql


def test_listar_vacio_devuelve_lista_vacia(
    client: TestClient, cliente_activo: MagicMock
) -> None:
    cliente_activo.execute.return_value.all.return_value = []

    respuesta = client.get("/api/documents", headers=_auth_headers("omint"))

    assert respuesta.status_code == 200
    assert respuesta.json() == []


@pytest.mark.parametrize("headers", [{}, {"Authorization": ""}, {"Authorization": "Bearer   "}])
def test_listar_sin_token_401(
    client: TestClient, cliente_activo: MagicMock, headers: dict[str, str]
) -> None:
    respuesta = client.get("/api/documents", headers=headers)

    _assert_error(respuesta, 401, "TOKEN_MISSING")
    assert respuesta.headers.get("www-authenticate") == "Bearer"
    cliente_activo.execute.assert_not_called()


def test_listar_cliente_desconocido_400(client: TestClient, db_falsa: MagicMock) -> None:
    _cliente_desconocido(db_falsa)

    respuesta = client.get("/api/documents", headers=_auth_headers("nadie"))

    cuerpo = _assert_error(respuesta, 400, "UNKNOWN_CLIENT")
    assert "nadie" in cuerpo["mensaje"]
    db_falsa.execute.assert_not_called()


# --- DELETE /api/documents/{id} ---------------------------------------------------------


def test_borrar_ok_204_borra_chunks_y_documento(
    client: TestClient, cliente_activo: MagicMock
) -> None:
    documento = uuid4()
    cliente_activo.scalar.return_value = documento

    respuesta = client.delete(f"/api/documents/{documento}", headers=_auth_headers("omint"))

    assert respuesta.status_code == 204
    assert respuesta.content == b""
    borrados = _deletes(cliente_activo)
    assert [d.table.name for d in borrados] == ["chunks", "documents"]
    cliente_activo.commit.assert_called_once()


def test_borrar_inexistente_404(client: TestClient, cliente_activo: MagicMock) -> None:
    cliente_activo.scalar.return_value = None

    respuesta = client.delete(f"/api/documents/{uuid4()}", headers=_auth_headers("omint"))

    cuerpo = _assert_error(respuesta, 404, "DOCUMENT_NOT_FOUND")
    assert cuerpo["mensaje"] == "El documento no existe."
    assert _deletes(cliente_activo) == []
    cliente_activo.commit.assert_not_called()


def test_borrar_de_otro_cliente_404_igual_que_inexistente(
    client: TestClient, cliente_activo: MagicMock
) -> None:
    """La búsqueda filtra por id Y cliente: el de otro cliente no aparece y da el mismo 404."""
    cliente_activo.scalar.return_value = None

    respuesta = client.delete(f"/api/documents/{uuid4()}", headers=_auth_headers("otro"))

    cuerpo = _assert_error(respuesta, 404, "DOCUMENT_NOT_FOUND")
    assert cuerpo["mensaje"] == "El documento no existe."
    consulta = cliente_activo.scalar.call_args.args[0]
    sql = str(consulta.compile(compile_kwargs={"literal_binds": True}))
    assert "documents.client_id = 'otro'" in sql
    assert _deletes(cliente_activo) == []


def test_borrar_id_que_no_es_uuid_422(client: TestClient, cliente_activo: MagicMock) -> None:
    respuesta = client.delete("/api/documents/no-es-uuid", headers=_auth_headers("omint"))

    cuerpo = _assert_error(respuesta, 422, "VALIDATION_ERROR")
    assert "document_id" in cuerpo["mensaje"]
    cliente_activo.scalar.assert_not_called()


def test_borrar_sin_token_401(client: TestClient, cliente_activo: MagicMock) -> None:
    respuesta = client.delete(f"/api/documents/{uuid4()}")

    _assert_error(respuesta, 401, "TOKEN_MISSING")
    assert respuesta.headers.get("www-authenticate") == "Bearer"
    cliente_activo.scalar.assert_not_called()


def test_borrar_cliente_desconocido_400(client: TestClient, db_falsa: MagicMock) -> None:
    _cliente_desconocido(db_falsa)

    respuesta = client.delete(f"/api/documents/{uuid4()}", headers=_auth_headers("nadie"))

    _assert_error(respuesta, 400, "UNKNOWN_CLIENT")
    db_falsa.scalar.assert_not_called()


def test_resubir_despues_de_borrar_da_201(
    client: TestClient, cliente_activo: MagicMock
) -> None:
    """Tras borrar, la búsqueda por hash no encuentra nada y la ingesta crea un documento nuevo."""
    documento = uuid4()
    cliente_activo.scalar.return_value = documento
    assert client.delete(
        f"/api/documents/{documento}", headers=_auth_headers("omint")
    ).status_code == 204

    cliente_activo.scalar.return_value = None  # ya no está indexado

    def _flush() -> None:  # la sesión simulada no asigna el id como lo haría la base
        cliente_activo.add.call_args.args[0].id = uuid4()

    cliente_activo.flush.side_effect = _flush

    respuesta = client.post(
        "/api/documents",
        data={"clienteId": "omint"},
        files={"file": ("manual.md", b"# Manual\n\nTexto.\n", "text/markdown")},
    )

    assert respuesta.status_code == 201
    assert respuesta.json()["alreadyIndexed"] is False


# --- Servicio y helper -------------------------------------------------------------------


def test_borrar_documento_servicio_no_encontrado() -> None:
    db = MagicMock()
    db.scalar.return_value = None
    with pytest.raises(DocumentoNoEncontradoError):
        borrar_documento(db, "omint", uuid4())
    db.execute.assert_not_called()
    db.commit.assert_not_called()


def test_borrar_documento_servicio_filtra_por_id_y_cliente() -> None:
    db = MagicMock()
    documento = UUID("12345678-1234-5678-1234-567812345678")
    db.scalar.return_value = documento

    borrar_documento(db, "omint", documento)

    borrados = _deletes(db)
    assert [d.table.name for d in borrados] == [Chunk.__tablename__, Document.__tablename__]
    sql = str(borrados[1].compile(compile_kwargs={"literal_binds": True}))
    assert "documents.client_id = 'omint'" in sql
    db.commit.assert_called_once()


def test_resolver_cliente_id() -> None:
    db = MagicMock()
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    assert resolver_cliente_id(db, "  omint ") == "omint"

    for valor in (None, "", "  "):
        with pytest.raises(ApiError) as error:
            resolver_cliente_id(db, valor)
        assert error.value.error == "BAD_REQUEST"

    db.get.return_value = Cliente(id="viejo", nombre="Viejo", activo=False)
    with pytest.raises(ApiError) as error:
        resolver_cliente_id(db, "viejo")
    assert error.value.error == "UNKNOWN_CLIENT"
