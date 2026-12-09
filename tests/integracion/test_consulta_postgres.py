"""Tests de integración de POST /api/query contra PostgreSQL + pgvector."""

from collections.abc import Callable
from uuid import UUID

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Chunk, Cliente

MD_DEBITOS = (
    "# Manual de auditoría\n\n"
    "Introducción general al sistema de auditoría médica.\n\n"
    "## Registro de débitos\n\n"
    "Para registrar un débito seleccione el motivo correspondiente y confirme el importe.\n\n"
    "## Cierre mensual\n\n"
    "El cierre mensual consolida las liquidaciones aprobadas del período.\n"
).encode("utf-8")


@pytest.mark.integracion
def test_post_query_devuelve_chunk_subido_con_score_uno_y_metadatos(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    """Subir un .md para omint y consultar el texto exacto de un chunk lo trae primero con score ≈ 1."""
    subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("guia_debitos.md", MD_DEBITOS, "text/markdown")},
    )
    assert subida.status_code == 201
    doc_id = subida.json()["documentId"]

    chunks = db_integracion.scalars(
        select(Chunk)
        .where(Chunk.document_id == UUID(doc_id))
        .order_by(Chunk.chunk_index)
    ).all()
    assert len(chunks) >= 2
    chunk_objetivo = next(c for c in chunks if "registrar un débito" in c.content)

    consulta = client_integracion.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": chunk_objetivo.content, "k": 3},
    )

    assert consulta.status_code == 200
    cuerpo = consulta.json()
    assert cuerpo["question"] == chunk_objetivo.content.strip()
    assert cuerpo["k"] == 3
    assert cuerpo["resultsCount"] == len(cuerpo["results"])
    assert cuerpo["resultsCount"] >= 1

    primero = cuerpo["results"][0]
    assert primero["content"] == chunk_objetivo.content
    assert primero["score"] == pytest.approx(1.0, abs=1e-4)
    assert primero["documentId"] == doc_id
    assert primero["filename"] == "guia_debitos.md"
    assert primero["source"] == "upload"
    assert primero["repo"] is None
    assert primero["path"] is None
    assert primero["page"] == chunk_objetivo.page_number
    assert primero["chunkIndex"] == chunk_objetivo.chunk_index


@pytest.mark.integracion
def test_post_query_aislamiento_entre_clientes(
    client_integracion: TestClient,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
) -> None:
    """Un cliente sin documentos recibe results vacío aunque otro cliente tenga el texto exacto."""
    crear_cliente("demo", "Demo")

    subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("guia_debitos.md", MD_DEBITOS, "text/markdown")},
    )
    assert subida.status_code == 201

    consulta_demo = client_integracion.post(
        "/api/query",
        headers=auth_headers("demo"),
        json={"question": "Para registrar un débito seleccione el motivo correspondiente.", "k": 5},
    )

    assert consulta_demo.status_code == 200
    assert consulta_demo.json() == {
        "question": "Para registrar un débito seleccione el motivo correspondiente.",
        "k": 5,
        "resultsCount": 0,
        "results": [],
    }
