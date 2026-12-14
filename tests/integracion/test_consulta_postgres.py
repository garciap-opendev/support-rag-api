"""Tests de integración de POST /api/query contra PostgreSQL + pgvector."""

from collections.abc import Callable
from uuid import UUID

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.consulta import (
    MENSAJE_EVIDENCIA_INSUFICIENTE,
    MENSAJE_EVIDENCIA_SUFICIENTE,
    MENSAJE_SIN_DOCUMENTOS,
)
from app.config import settings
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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Subir un .md para omint y consultar el texto exacto de un chunk lo trae primero con score ≈ 1 y evidencia suficiente."""
    monkeypatch.setattr(settings, "evidencia_backend", "umbral")
    monkeypatch.setattr(settings, "umbral_evidencia", 0.865)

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
    assert cuerpo["sufficientEvidence"] is True
    assert cuerpo["bestScore"] == pytest.approx(1.0, abs=1e-4)
    assert cuerpo["threshold"] == 0.865
    assert cuerpo["reason"] == "score_suficiente"
    assert cuerpo["message"] == MENSAJE_EVIDENCIA_SUFICIENTE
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
def test_post_query_evidencia_insuficiente_devuelve_resultados_como_fuentes(
    client_integracion: TestClient,
    auth_headers: Callable[..., dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con umbral 1.0 y una pregunta distinta al texto indexado -> sufficientEvidence=false pero devuelve results."""
    monkeypatch.setattr(settings, "evidencia_backend", "umbral")
    monkeypatch.setattr(settings, "umbral_evidencia", 1.0)

    subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("guia_debitos.md", MD_DEBITOS, "text/markdown")},
    )
    assert subida.status_code == 201

    consulta = client_integracion.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "Pregunta distinta al texto literal de los chunks", "k": 3},
    )

    assert consulta.status_code == 200
    cuerpo = consulta.json()
    assert cuerpo["sufficientEvidence"] is False
    assert cuerpo["threshold"] == 1.0
    assert cuerpo["reason"] == "score_bajo_umbral"
    assert cuerpo["message"] == MENSAJE_EVIDENCIA_INSUFICIENTE
    assert isinstance(cuerpo["bestScore"], float)
    assert cuerpo["bestScore"] < 1.0
    assert cuerpo["resultsCount"] >= 1
    assert len(cuerpo["results"]) == cuerpo["resultsCount"]


@pytest.mark.integracion
def test_post_query_aislamiento_entre_clientes(
    client_integracion: TestClient,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un cliente sin documentos recibe results vacío y sin_resultados aunque otro cliente tenga el texto exacto."""
    monkeypatch.setattr(settings, "evidencia_backend", "umbral")
    monkeypatch.setattr(settings, "umbral_evidencia", 0.865)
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
        "repos": None,
        "sufficientEvidence": False,
        "bestScore": None,
        "threshold": 0.865,
        "reason": "sin_resultados",
        "message": MENSAJE_SIN_DOCUMENTOS,
        "resultsCount": 0,
        "results": [],
    }
