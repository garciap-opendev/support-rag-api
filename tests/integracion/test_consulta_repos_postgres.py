"""Tests de integración del filtro `repos` en POST /api/query contra PostgreSQL + pgvector (M2-19)."""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app.api.consulta import MENSAJE_SIN_DOCUMENTOS
from app.config import RepoConfig, settings
from app.models import Cliente
from app.services.ingestion import ingest_repo_document

TEXTO_UPLOAD = "Manual subido por archivo para auditoría interna de omint."
TEXTO_REPO_A = "Guía operativa del repositorio A de omint sobre débitos."
TEXTO_REPO_B = "Guía operativa del repositorio B de omint sobre liquidaciones."
TEXTO_DEMO_REPO_A = "Documento confidencial exclusivo del cliente demo en owner/a."


@dataclass(frozen=True)
class _EscenarioRepos:
    doc_upload_id: str
    doc_omint_a_id: UUID
    doc_omint_b_id: UUID
    doc_demo_a_id: UUID


def _sembrar_escenario(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> _EscenarioRepos:
    """Crea `demo` en `clientes`, configura `REPOS_POR_CLIENTE` y siembra upload + docs de GitHub."""
    monkeypatch.setattr(settings, "evidencia_backend", "umbral")
    monkeypatch.setattr(settings, "umbral_evidencia", 0.865)
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {
            "omint": [
                RepoConfig(repo="owner/a", rama="main", carpeta="docs", activo=True),
                RepoConfig(repo="owner/b", rama="main", carpeta="docs", activo=True),
                RepoConfig(repo="owner/vacio", rama="main", carpeta="docs", activo=True),
            ],
            "demo": [
                RepoConfig(repo="owner/a", rama="main", carpeta="docs", activo=True),
            ],
        },
    )

    crear_cliente("demo", "Demo")

    subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={
            "file": (
                "manual_upload.md",
                f"# Manual Upload\n\n{TEXTO_UPLOAD}\n".encode("utf-8"),
                "text/markdown",
            )
        },
    )
    assert subida.status_code == 201
    doc_upload_id = subida.json()["documentId"]

    res_a = ingest_repo_document(
        db_integracion,
        client_id="omint",
        repo="owner/a",
        path="docs/guia_a.md",
        commit_sha="aaa1111",
        file_bytes=f"# Repo A\n\n{TEXTO_REPO_A}\n".encode("utf-8"),
    )
    res_b = ingest_repo_document(
        db_integracion,
        client_id="omint",
        repo="owner/b",
        path="docs/guia_b.md",
        commit_sha="bbb2222",
        file_bytes=f"# Repo B\n\n{TEXTO_REPO_B}\n".encode("utf-8"),
    )
    res_demo = ingest_repo_document(
        db_integracion,
        client_id="demo",
        repo="owner/a",
        path="docs/secreto_demo.md",
        commit_sha="ddd3333",
        file_bytes=f"# Demo Repo A\n\n{TEXTO_DEMO_REPO_A}\n".encode("utf-8"),
    )

    return _EscenarioRepos(
        doc_upload_id=doc_upload_id,
        doc_omint_a_id=res_a.document_id,
        doc_omint_b_id=res_b.document_id,
        doc_demo_a_id=res_demo.document_id,
    )


@pytest.mark.integracion
def test_post_query_sin_repos_devuelve_upload_y_ambos_repos_del_cliente(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin `repos`, aparecen el upload, `owner/a` y `owner/b` de `omint`, nunca el de `demo`."""
    escenario = _sembrar_escenario(
        client_integracion, db_integracion, auth_headers, crear_cliente, monkeypatch
    )

    respuesta = client_integracion.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": TEXTO_REPO_A, "k": 10},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["repos"] is None
    assert cuerpo["resultsCount"] == 3

    doc_ids = {item["documentId"] for item in cuerpo["results"]}
    assert doc_ids == {
        escenario.doc_upload_id,
        str(escenario.doc_omint_a_id),
        str(escenario.doc_omint_b_id),
    }
    assert str(escenario.doc_demo_a_id) not in doc_ids
    assert {item["repo"] for item in cuerpo["results"]} == {None, "owner/a", "owner/b"}


@pytest.mark.integracion
def test_post_query_con_un_repo_filtra_solo_ese_repo_y_excluye_upload(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con `repos: ["OWNER/A"]`, solo vuelven chunks de `owner/a` de `omint`, sin upload ni `owner/b`."""
    escenario = _sembrar_escenario(
        client_integracion, db_integracion, auth_headers, crear_cliente, monkeypatch
    )

    respuesta = client_integracion.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": TEXTO_UPLOAD, "k": 10, "repos": ["  OWNER/A  "]},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["repos"] == ["owner/a"]
    assert cuerpo["resultsCount"] >= 1
    assert all(item["repo"] == "owner/a" for item in cuerpo["results"])
    assert all(item["source"] == "github" for item in cuerpo["results"])
    assert all(item["documentId"] == str(escenario.doc_omint_a_id) for item in cuerpo["results"])


@pytest.mark.integracion
def test_post_query_con_dos_repos_devuelve_solo_esos_dos_sin_upload(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con `repos: ["owner/a", "owner/b"]`, devuelve únicamente documentos de esos dos repos."""
    escenario = _sembrar_escenario(
        client_integracion, db_integracion, auth_headers, crear_cliente, monkeypatch
    )

    respuesta = client_integracion.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": TEXTO_UPLOAD, "k": 10, "repos": ["owner/a", "owner/b"]},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["repos"] == ["owner/a", "owner/b"]
    assert cuerpo["resultsCount"] == 2
    assert {item["repo"] for item in cuerpo["results"]} == {"owner/a", "owner/b"}
    assert all(item["source"] == "github" for item in cuerpo["results"])
    assert {item["documentId"] for item in cuerpo["results"]} == {
        str(escenario.doc_omint_a_id),
        str(escenario.doc_omint_b_id),
    }


@pytest.mark.integracion
def test_post_query_con_repos_nunca_cruza_otro_cliente_en_mismo_repo(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Aunque `demo` tenga texto exacto en `owner/a`, `omint` con `repos: ["owner/a"]` nunca lo recibe."""
    escenario = _sembrar_escenario(
        client_integracion, db_integracion, auth_headers, crear_cliente, monkeypatch
    )

    respuesta = client_integracion.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": TEXTO_DEMO_REPO_A, "k": 10, "repos": ["owner/a"]},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["repos"] == ["owner/a"]
    assert cuerpo["resultsCount"] == 1
    assert cuerpo["results"][0]["documentId"] == str(escenario.doc_omint_a_id)
    assert all(
        item["documentId"] != str(escenario.doc_demo_a_id) for item in cuerpo["results"]
    )
    assert all(TEXTO_DEMO_REPO_A not in item["content"] for item in cuerpo["results"])


@pytest.mark.integracion
def test_post_query_con_repo_configurado_sin_documentos_responde_200_vacio(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un repo configurado para el cliente pero aún sin sincronizar responde 200 sin_resultados."""
    _sembrar_escenario(
        client_integracion, db_integracion, auth_headers, crear_cliente, monkeypatch
    )

    respuesta = client_integracion.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": TEXTO_REPO_A, "k": 5, "repos": ["owner/vacio"]},
    )

    assert respuesta.status_code == 200
    assert respuesta.json() == {
        "question": TEXTO_REPO_A,
        "k": 5,
        "repos": ["owner/vacio"],
        "sufficientEvidence": False,
        "bestScore": None,
        "threshold": 0.865,
        "reason": "sin_resultados",
        "message": MENSAJE_SIN_DOCUMENTOS,
        "resultsCount": 0,
        "results": [],
        "evidenceCount": 0,
        "evidence": [],
        "evidenceIds": [],
    }
