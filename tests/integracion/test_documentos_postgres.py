"""Tests de integración contra PostgreSQL + pgvector real (migraciones Alembic).

Se ejecutan con `pytest -m integracion -v` apuntando `TEST_DATABASE_URL` (o `DATABASE_URL`)
a una base PostgreSQL de pruebas con extensión `pgvector`.
"""

from collections.abc import Callable
import hashlib
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import REVISION_INICIAL
from app.models import Chunk, Cliente, Document

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CHICO_PDF = REPO_ROOT / "postman" / "archivos" / "chico.pdf"

MD_MULTISECCION = (
    "# Manual de soporte\n\n"
    "Introducción general al sistema de gestión de tickets.\n\n"
    "## Alta de usuarios\n\n"
    "Para dar de alta un usuario se debe verificar el legajo y el rol asignado.\n\n"
    "## Recuperación de clave\n\n"
    "El restablecimiento de contraseña envía un enlace válido por 15 minutos.\n"
).encode("utf-8")


@pytest.mark.integracion
def test_health_y_esquema_migrado_con_pgvector(
    client_integracion: TestClient,
    db_integracion: Session,
) -> None:
    """/health responde 200 y el esquema migrado por Alembic tiene pgvector, HNSW y cliente inicial."""
    respuesta = client_integracion.get("/health")
    assert respuesta.status_code == 200
    assert respuesta.json() == {"status": "ok", "database": "connected"}

    revision = db_integracion.execute(
        text("SELECT version_num FROM alembic_version")
    ).scalar_one()
    assert revision == REVISION_INICIAL

    extension_vector = db_integracion.execute(
        text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
    ).scalar_one_or_none()
    assert extension_vector == "vector"

    tipo_embedding = db_integracion.execute(
        text(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding' "
            "AND NOT attisdropped"
        )
    ).scalar_one()
    assert tipo_embedding == "vector(384)"

    indice_hnsw = db_integracion.execute(
        text(
            "SELECT indexname FROM pg_indexes "
            "WHERE tablename = 'chunks' AND indexname = 'ix_chunks_embedding_hnsw'"
        )
    ).scalar_one_or_none()
    assert indice_hnsw == "ix_chunks_embedding_hnsw"

    omint = db_integracion.get(Cliente, "omint")
    assert omint is not None
    assert omint.activo is True


@pytest.mark.integracion
def test_ingesta_pdf_persiste_vectores_384_en_pgvector(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    """Ingestar un PDF real guarda el documento y sus embeddings vector(384) en pgvector."""
    pdf_bytes = CHICO_PDF.read_bytes()

    respuesta = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("chico.pdf", pdf_bytes, "application/pdf")},
    )

    assert respuesta.status_code == 201
    cuerpo = respuesta.json()
    assert cuerpo["alreadyIndexed"] is False
    assert cuerpo["chunksCount"] >= 1
    doc_id = UUID(cuerpo["documentId"])

    doc = db_integracion.get(Document, doc_id)
    assert doc is not None
    assert doc.client_id == "omint"
    assert doc.filename == "chico.pdf"
    assert doc.file_hash == hashlib.sha256(pdf_bytes).hexdigest()
    assert doc.content.strip() != ""

    dims = db_integracion.execute(
        text("SELECT vector_dims(embedding) FROM chunks WHERE document_id = :doc_id"),
        {"doc_id": doc_id},
    ).scalars().all()
    assert len(dims) == cuerpo["chunksCount"]
    assert all(dim == 384 for dim in dims)


@pytest.mark.integracion
def test_aislamiento_por_cliente_get_y_delete(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
) -> None:
    """GET y DELETE de un cliente no ven ni pueden borrar documentos de otro cliente."""
    crear_cliente("demo", "Demo")

    resp_omint = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("omint.md", b"# OMINT\n\nContenido exclusivo de OMINT.\n", "text/markdown")},
    )
    resp_demo = client_integracion.post(
        "/api/documents",
        headers=auth_headers("demo"),
        files={"file": ("demo.md", b"# Demo\n\nContenido exclusivo de Demo.\n", "text/markdown")},
    )
    assert resp_omint.status_code == 201
    assert resp_demo.status_code == 201
    doc_omint_id = resp_omint.json()["documentId"]
    doc_demo_id = resp_demo.json()["documentId"]

    listado_omint = client_integracion.get("/api/documents", headers=auth_headers("omint"))
    assert listado_omint.status_code == 200
    assert [d["id"] for d in listado_omint.json()] == [doc_omint_id]
    assert [d["filename"] for d in listado_omint.json()] == ["omint.md"]

    listado_demo = client_integracion.get("/api/documents", headers=auth_headers("demo"))
    assert listado_demo.status_code == 200
    assert [d["id"] for d in listado_demo.json()] == [doc_demo_id]
    assert [d["filename"] for d in listado_demo.json()] == ["demo.md"]

    # demo intenta borrar el documento de omint -> 404 sin revelar existencia y sin tocar la base.
    borrado_cruzado = client_integracion.delete(
        f"/api/documents/{doc_omint_id}",
        headers=auth_headers("demo"),
    )
    assert borrado_cruzado.status_code == 404
    assert borrado_cruzado.json() == {
        "error": "DOCUMENT_NOT_FOUND",
        "mensaje": "El documento no existe.",
    }

    doc_omint_uuid = UUID(doc_omint_id)
    assert db_integracion.get(Document, doc_omint_uuid) is not None
    chunks_omint = db_integracion.scalar(
        select(func.count(Chunk.id)).where(Chunk.document_id == doc_omint_uuid)
    )
    assert chunks_omint == resp_omint.json()["chunksCount"]

    # omint sigue viendo su documento intacto.
    listado_omint_despues = client_integracion.get(
        "/api/documents", headers=auth_headers("omint")
    )
    assert [d["id"] for d in listado_omint_despues.json()] == [doc_omint_id]


@pytest.mark.integracion
def test_mismo_archivo_para_dos_clientes_genera_dos_documentos_distintos(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
) -> None:
    """Subir el mismo archivo para dos clientes distintos crea dos documentos independientes."""
    crear_cliente("demo", "Demo")

    resp_omint = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual.md", MD_MULTISECCION, "text/markdown")},
    )
    resp_demo = client_integracion.post(
        "/api/documents",
        headers=auth_headers("demo"),
        files={"file": ("manual.md", MD_MULTISECCION, "text/markdown")},
    )

    assert resp_omint.status_code == 201
    assert resp_demo.status_code == 201
    cuerpo_omint = resp_omint.json()
    cuerpo_demo = resp_demo.json()
    assert cuerpo_omint["alreadyIndexed"] is False
    assert cuerpo_demo["alreadyIndexed"] is False
    assert cuerpo_omint["documentId"] != cuerpo_demo["documentId"]
    assert cuerpo_omint["chunksCount"] == cuerpo_demo["chunksCount"] >= 2

    file_hash = hashlib.sha256(MD_MULTISECCION).hexdigest()
    docs = db_integracion.scalars(
        select(Document).where(Document.file_hash == file_hash).order_by(Document.client_id)
    ).all()
    assert [(doc.client_id, str(doc.id)) for doc in docs] == [
        ("demo", cuerpo_demo["documentId"]),
        ("omint", cuerpo_omint["documentId"]),
    ]

    for doc in docs:
        cantidad_chunks = db_integracion.scalar(
            select(func.count(Chunk.id)).where(Chunk.document_id == doc.id)
        )
        assert cantidad_chunks == cuerpo_omint["chunksCount"]


@pytest.mark.integracion
def test_reenviar_mismo_archivo_al_mismo_cliente_no_duplica(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    """Reenviar el mismo archivo al mismo cliente devuelve 200 sin duplicar documento ni chunks."""
    primera = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual.md", MD_MULTISECCION, "text/markdown")},
    )
    assert primera.status_code == 201
    cuerpo_primera = primera.json()
    assert cuerpo_primera["alreadyIndexed"] is False
    assert cuerpo_primera["chunksCount"] >= 2

    segunda = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual-copia.md", MD_MULTISECCION, "text/markdown")},
    )
    assert segunda.status_code == 200
    cuerpo_segunda = segunda.json()
    assert cuerpo_segunda["alreadyIndexed"] is True
    assert cuerpo_segunda["documentId"] == cuerpo_primera["documentId"]
    assert cuerpo_segunda["chunksCount"] == cuerpo_primera["chunksCount"]

    total_docs = db_integracion.scalar(
        select(func.count(Document.id)).where(Document.client_id == "omint")
    )
    assert total_docs == 1

    total_chunks = db_integracion.scalar(
        select(func.count(Chunk.id)).where(
            Chunk.document_id == UUID(cuerpo_primera["documentId"])
        )
    )
    assert total_chunks == cuerpo_primera["chunksCount"]


@pytest.mark.integracion
def test_restriccion_unique_client_id_file_hash_en_postgres(
    db_integracion: Session,
) -> None:
    """PostgreSQL rechaza insertar dos documentos con el mismo (client_id, file_hash)."""
    file_hash = hashlib.sha256(b"contenido-duplicado").hexdigest()
    db_integracion.add(
        Document(
            client_id="omint",
            filename="uno.md",
            file_hash=file_hash,
            content="Primero",
            source="upload",
        )
    )
    db_integracion.commit()

    db_integracion.add(
        Document(
            client_id="omint",
            filename="dos.md",
            file_hash=file_hash,
            content="Segundo",
            source="upload",
        )
    )
    with pytest.raises(IntegrityError, match="uq_documents_client_hash"):
        db_integracion.commit()
    db_integracion.rollback()


@pytest.mark.integracion
def test_delete_http_borra_documento_y_chunks_y_permite_resubir(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    """DELETE /api/documents/{id} elimina documento y chunks y permite volver a subirlo como nuevo."""
    subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual.md", MD_MULTISECCION, "text/markdown")},
    )
    assert subida.status_code == 201
    doc_id = UUID(subida.json()["documentId"])
    assert subida.json()["chunksCount"] >= 2

    assert (
        db_integracion.scalar(
            select(func.count(Chunk.id)).where(Chunk.document_id == doc_id)
        )
        == subida.json()["chunksCount"]
    )

    borrado = client_integracion.delete(
        f"/api/documents/{doc_id}",
        headers=auth_headers("omint"),
    )
    assert borrado.status_code == 204
    assert borrado.content == b""

    assert db_integracion.get(Document, doc_id) is None
    assert (
        db_integracion.scalar(
            select(func.count(Chunk.id)).where(Chunk.document_id == doc_id)
        )
        == 0
    )

    borrado_repetido = client_integracion.delete(
        f"/api/documents/{doc_id}",
        headers=auth_headers("omint"),
    )
    assert borrado_repetido.status_code == 404
    assert borrado_repetido.json()["error"] == "DOCUMENT_NOT_FOUND"

    resubida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual.md", MD_MULTISECCION, "text/markdown")},
    )
    assert resubida.status_code == 201
    assert resubida.json()["alreadyIndexed"] is False
    assert resubida.json()["documentId"] != str(doc_id)


@pytest.mark.integracion
def test_borrar_documento_en_postgres_borra_chunks_en_cascada(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    """Borrar directamente la fila en `documents` elimina sus `chunks` por ON DELETE CASCADE."""
    subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual.md", MD_MULTISECCION, "text/markdown")},
    )
    assert subida.status_code == 201
    doc_id = UUID(subida.json()["documentId"])
    chunks_antes = db_integracion.scalar(
        select(func.count(Chunk.id)).where(Chunk.document_id == doc_id)
    )
    assert chunks_antes == subida.json()["chunksCount"] >= 2

    # Borrado directo sobre `documents` sin tocar `chunks`: depende exclusivamente de la FK CASCADE.
    db_integracion.execute(
        text("DELETE FROM documents WHERE id = :doc_id"),
        {"doc_id": doc_id},
    )
    db_integracion.commit()

    chunks_despues = db_integracion.scalar(
        select(func.count(Chunk.id)).where(Chunk.document_id == doc_id)
    )
    assert chunks_despues == 0
