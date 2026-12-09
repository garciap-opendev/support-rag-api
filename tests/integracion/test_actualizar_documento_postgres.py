"""Integración (PostgreSQL + pgvector): PUT /api/documents/{id} y aviso de documento ya indexado.

Se ejecutan con `pytest -m integracion -v` apuntando `TEST_DATABASE_URL` a una base de pruebas.
"""

from collections.abc import Callable
import hashlib
from uuid import UUID

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Chunk, Cliente, Document
from app.services.embeddings import get_embedding_provider

MD_V1 = (
    "# Manual de soporte\n\n"
    "Introducción a la versión uno del sistema de tickets.\n\n"
    "## Alta de usuarios\n\n"
    "Versión uno: el alta se pide por correo al área de sistemas.\n"
).encode("utf-8")

MD_V2 = (
    "# Manual de soporte\n\n"
    "Introducción a la versión dos del sistema de tickets.\n\n"
    "## Alta de usuarios\n\n"
    "Versión dos: el alta se hace desde el portal de autogestión.\n\n"
    "## Recuperación de clave\n\n"
    "El enlace de restablecimiento vence a los 15 minutos.\n\n"
    "## Bajas\n\n"
    "Las bajas se procesan al cierre del día.\n"
).encode("utf-8")

MD_OTRO = b"# Otro documento\n\nContenido completamente distinto.\n"


def _subir(
    client: TestClient,
    headers: dict[str, str],
    contenido: bytes,
    nombre: str = "manual.md",
):
    return client.post(
        "/api/documents",
        headers=headers,
        files={"file": (nombre, contenido, "text/markdown")},
    )


def _actualizar(
    client: TestClient,
    headers: dict[str, str],
    document_id: str | UUID,
    contenido: bytes,
    nombre: str = "manual.md",
):
    return client.put(
        f"/api/documents/{document_id}",
        headers=headers,
        files={"file": (nombre, contenido, "text/markdown")},
    )


def _chunks(db: Session, document_id: UUID) -> list[Chunk]:
    db.expire_all()
    return list(
        db.scalars(
            select(Chunk).where(Chunk.document_id == document_id).order_by(Chunk.chunk_index)
        ).all()
    )


def _documento(db: Session, document_id: UUID) -> Document | None:
    db.expire_all()
    return db.get(Document, document_id)


@pytest.mark.integracion
def test_reenviar_documento_indexado_devuelve_aviso_de_put_sin_duplicar(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    primera = _subir(client_integracion, auth_headers("omint"), MD_V1)
    assert primera.status_code == 201
    assert "warning" not in primera.json()
    doc_id = primera.json()["documentId"]
    chunks_antes = [c.id for c in _chunks(db_integracion, UUID(doc_id))]

    segunda = _subir(client_integracion, auth_headers("omint"), MD_V1, nombre="copia.md")

    assert segunda.status_code == 200
    cuerpo = segunda.json()
    assert cuerpo["alreadyIndexed"] is True
    assert cuerpo["documentId"] == doc_id
    assert cuerpo["chunksCount"] == primera.json()["chunksCount"]
    assert cuerpo["message"] == "El documento ya estaba indexado para este cliente."
    assert f"PUT /api/documents/{doc_id}" in cuerpo["warning"]

    # No se duplicó ni se reprocesó: mismos chunks (mismos ids) y un solo documento.
    assert db_integracion.scalar(
        select(func.count(Document.id)).where(Document.client_id == "omint")
    ) == 1
    assert [c.id for c in _chunks(db_integracion, UUID(doc_id))] == chunks_antes
    assert _documento(db_integracion, UUID(doc_id)).filename == "manual.md"


@pytest.mark.integracion
def test_put_reemplaza_contenido_y_recalcula_fragmentos_y_vectores(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    subida = _subir(client_integracion, auth_headers("omint"), MD_V1)
    assert subida.status_code == 201
    doc_id = UUID(subida.json()["documentId"])
    ids_viejos = {c.id for c in _chunks(db_integracion, doc_id)}
    assert len(ids_viejos) == subida.json()["chunksCount"] == 2

    respuesta = _actualizar(
        client_integracion, auth_headers("omint"), doc_id, MD_V2, nombre="manual-v2.md"
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["documentId"] == str(doc_id)
    assert cuerpo["updated"] is True
    assert cuerpo["chunksCount"] == 4
    assert cuerpo["message"] == "Documento actualizado correctamente."

    doc = _documento(db_integracion, doc_id)
    assert doc is not None
    assert doc.client_id == "omint"
    assert doc.filename == "manual-v2.md"
    assert doc.file_hash == hashlib.sha256(MD_V2).hexdigest()
    assert "versión dos" in doc.content
    assert "versión uno" not in doc.content
    assert doc.source == "upload"

    chunks = _chunks(db_integracion, doc_id)
    assert len(chunks) == 4
    assert ids_viejos.isdisjoint({c.id for c in chunks})
    assert [c.chunk_index for c in chunks] == [0, 1, 2, 3]
    assert [c.page_number for c in chunks] == [1, 2, 3, 4]
    assert all("versión uno" not in c.content.lower() for c in chunks)
    assert any("autogestión" in c.content for c in chunks)

    # Vectores recalculados a partir del contenido nuevo (proveedor `fake` determinista).
    esperados = get_embedding_provider().embed_texts([c.content for c in chunks])
    for chunk, esperado in zip(chunks, esperados, strict=True):
        assert len(chunk.embedding) == settings.embedding_dimension
        assert list(chunk.embedding) == pytest.approx(esperado, abs=1e-6)

    total_chunks_cliente = db_integracion.scalar(
        select(func.count(Chunk.id)).join(Document).where(Document.client_id == "omint")
    )
    assert total_chunks_cliente == 4

    listado = client_integracion.get("/api/documents", headers=auth_headers("omint")).json()
    assert len(listado) == 1
    assert listado[0]["id"] == str(doc_id)
    assert listado[0]["fileHash"] == hashlib.sha256(MD_V2).hexdigest()
    assert listado[0]["chunksCount"] == 4


@pytest.mark.integracion
def test_deduplicacion_sigue_funcionando_despues_de_put(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    """Tras un PUT, reenviar la versión nueva es duplicado y la versión vieja vuelve a ser nueva."""
    doc_id = _subir(client_integracion, auth_headers("omint"), MD_V1).json()["documentId"]
    assert _actualizar(client_integracion, auth_headers("omint"), doc_id, MD_V2).status_code == 200

    reenvio_v2 = _subir(client_integracion, auth_headers("omint"), MD_V2)
    assert reenvio_v2.status_code == 200
    assert reenvio_v2.json()["alreadyIndexed"] is True
    assert reenvio_v2.json()["documentId"] == doc_id
    assert f"PUT /api/documents/{doc_id}" in reenvio_v2.json()["warning"]

    reenvio_v1 = _subir(client_integracion, auth_headers("omint"), MD_V1)
    assert reenvio_v1.status_code == 201
    assert reenvio_v1.json()["alreadyIndexed"] is False
    assert reenvio_v1.json()["documentId"] != doc_id

    assert db_integracion.scalar(
        select(func.count(Document.id)).where(Document.client_id == "omint")
    ) == 2


@pytest.mark.integracion
def test_put_con_mismo_contenido_no_reprocesa(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    subida = _subir(client_integracion, auth_headers("omint"), MD_V1)
    doc_id = UUID(subida.json()["documentId"])
    ids_antes = [c.id for c in _chunks(db_integracion, doc_id)]

    respuesta = _actualizar(
        client_integracion, auth_headers("omint"), doc_id, MD_V1, nombre="renombrado.md"
    )

    assert respuesta.status_code == 200
    assert respuesta.json()["updated"] is False
    assert respuesta.json()["chunksCount"] == len(ids_antes)
    assert [c.id for c in _chunks(db_integracion, doc_id)] == ids_antes
    assert _documento(db_integracion, doc_id).filename == "manual.md"


@pytest.mark.integracion
def test_put_aislamiento_por_cliente(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
) -> None:
    """Otro cliente no puede actualizar el documento (404) y el contenido de otro cliente no es duplicado."""
    crear_cliente("demo", "Demo")
    doc_omint = UUID(_subir(client_integracion, auth_headers("omint"), MD_V1).json()["documentId"])
    doc_demo = UUID(_subir(client_integracion, auth_headers("demo"), MD_V2).json()["documentId"])
    ids_omint = [c.id for c in _chunks(db_integracion, doc_omint)]

    cruzado = _actualizar(client_integracion, auth_headers("demo"), doc_omint, MD_OTRO)

    assert cruzado.status_code == 404
    assert cruzado.json() == {"error": "DOCUMENT_NOT_FOUND", "mensaje": "El documento no existe."}
    doc = _documento(db_integracion, doc_omint)
    assert doc.client_id == "omint"
    assert doc.file_hash == hashlib.sha256(MD_V1).hexdigest()
    assert [c.id for c in _chunks(db_integracion, doc_omint)] == ids_omint

    # omint puede usar el mismo contenido que tiene demo: la deduplicación es por cliente.
    propio = _actualizar(client_integracion, auth_headers("omint"), doc_omint, MD_V2)
    assert propio.status_code == 200
    assert propio.json()["updated"] is True

    doc_demo_db = _documento(db_integracion, doc_demo)
    assert doc_demo_db.client_id == "demo"
    assert doc_demo_db.file_hash == hashlib.sha256(MD_V2).hexdigest()
    assert len(_chunks(db_integracion, doc_demo)) == 4
    assert [d["id"] for d in client_integracion.get(
        "/api/documents", headers=auth_headers("demo")
    ).json()] == [str(doc_demo)]


@pytest.mark.integracion
def test_put_con_contenido_de_otro_documento_del_cliente_409(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    doc_a = UUID(_subir(client_integracion, auth_headers("omint"), MD_V1, "a.md").json()["documentId"])
    doc_b = UUID(_subir(client_integracion, auth_headers("omint"), MD_V2, "b.md").json()["documentId"])
    ids_a = [c.id for c in _chunks(db_integracion, doc_a)]

    respuesta = _actualizar(client_integracion, auth_headers("omint"), doc_a, MD_V2)

    assert respuesta.status_code == 409
    assert respuesta.json()["error"] == "DUPLICATE_DOCUMENT"
    assert str(doc_b) in respuesta.json()["mensaje"]
    assert _documento(db_integracion, doc_a).file_hash == hashlib.sha256(MD_V1).hexdigest()
    assert [c.id for c in _chunks(db_integracion, doc_a)] == ids_a


@pytest.mark.integracion
def test_put_inexistente_404(
    client_integracion: TestClient,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    respuesta = _actualizar(
        client_integracion,
        auth_headers("omint"),
        "00000000-0000-0000-0000-000000000000",
        MD_V1,
    )

    assert respuesta.status_code == 404
    assert respuesta.json()["error"] == "DOCUMENT_NOT_FOUND"


@pytest.mark.integracion
def test_put_es_atomico_si_falla_la_base_a_mitad_de_la_transaccion(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si Postgres rechaza los chunks nuevos (después de borrar los viejos), todo vuelve atrás."""
    subida = _subir(client_integracion, auth_headers("omint"), MD_V1)
    doc_id = UUID(subida.json()["documentId"])
    chunks_antes = [(c.id, c.content) for c in _chunks(db_integracion, doc_id)]

    import app.services.ingestion as ingestion

    filas_originales = ingestion._filas_chunks

    def _filas_con_dimension_invalida(document_id, contenido):
        filas = filas_originales(document_id, contenido)
        filas[-1].embedding = [0.1, 0.2, 0.3]  # vector(384) en Postgres: falla al hacer flush
        return filas

    monkeypatch.setattr(ingestion, "_filas_chunks", _filas_con_dimension_invalida)

    respuesta = _actualizar(client_integracion, auth_headers("omint"), doc_id, MD_V2)

    assert respuesta.status_code == 500
    assert respuesta.json()["error"] == "INTERNAL_ERROR"
    doc = _documento(db_integracion, doc_id)
    assert doc.file_hash == hashlib.sha256(MD_V1).hexdigest()
    assert doc.filename == "manual.md"
    assert "versión uno" in doc.content
    assert [(c.id, c.content) for c in _chunks(db_integracion, doc_id)] == chunks_antes
