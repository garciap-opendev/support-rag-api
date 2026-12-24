"""Integración (PostgreSQL + pgvector): endpoint POST /api/repos/sync (M2-18).

Usa `GitHubFalso` sobre `httpx.MockTransport` (sin internet ni Neon) contra `rag_test`.
"""

from collections.abc import Callable

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.config import RepoConfig, settings
from app.models import Cliente, Document
from tests.integracion.test_github_sync_postgres import (
    GitHubFalso,
    MD_FAQ,
    MD_GUIA_V1,
    MD_NUEVO,
    SHA_1,
)


def _inyectar_github_falso(
    monkeypatch: pytest.MonkeyPatch, fake: GitHubFalso
) -> None:
    """Hace que `sincronizar_repo` instancie un `ClienteGitHub` conectado al mock."""

    def _fabricar_cliente(*, token=None, **_kwargs):
        return fake.cliente(token=token)

    monkeypatch.setattr("app.services.github_sync.ClienteGitHub", _fabricar_cliente)


@pytest.mark.integracion
def test_post_repos_sync_primer_sync_completo_y_segundo_sin_cambios(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Primer POST /api/repos/sync crea docs en modo completo; el segundo da sin_cambios."""
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {
            "omint": [
                RepoConfig(repo="org/manuales", rama="main", carpeta="docs", activo=True)
            ]
        },
    )
    fake = GitHubFalso(
        head=SHA_1,
        commits={
            SHA_1: {
                "docs/guia.md": MD_GUIA_V1,
                "docs/faq.md": MD_FAQ,
                "README.md": MD_NUEVO,
            }
        },
    )
    _inyectar_github_falso(monkeypatch, fake)

    primero = client_integracion.post(
        "/api/repos/sync",
        headers=auth_headers("omint"),
        json={"repo": "  ORG/MANUALES  "},
    )

    assert primero.status_code == 200
    assert primero.json() == {
        "repo": "org/manuales",
        "branch": "main",
        "folder": "docs",
        "commitSha": SHA_1,
        "mode": "completo",
        "nuevos": 2,
        "actualizados": 0,
        "sinCambios": 0,
        "borrados": 0,
        "erroresCount": 0,
        "errores": [],
    }

    db_integracion.expire_all()
    docs = db_integracion.scalars(
        select(Document).where(
            Document.client_id == "omint",
            Document.source == "github",
            Document.repo == "org/manuales",
        )
    ).all()
    assert {doc.path for doc in docs} == {"docs/guia.md", "docs/faq.md"}
    assert all(doc.commit_sha == SHA_1 for doc in docs)

    # Subimos un archivo manual para verificar que GET /api/documents devuelve null en upload
    # y los metadatos de GitHub en los sincronizados.
    subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual.md", MD_NUEVO, "text/markdown")},
    )
    assert subida.status_code == 201

    listado = client_integracion.get("/api/documents", headers=auth_headers("omint"))
    assert listado.status_code == 200
    por_nombre = {item["filename"]: item for item in listado.json()}
    assert por_nombre["guia.md"]["source"] == "github"
    assert por_nombre["guia.md"]["repo"] == "org/manuales"
    assert por_nombre["guia.md"]["path"] == "docs/guia.md"
    assert por_nombre["guia.md"]["commitSha"] == SHA_1
    assert por_nombre["manual.md"]["source"] == "upload"
    assert por_nombre["manual.md"]["repo"] is None
    assert por_nombre["manual.md"]["path"] is None
    assert por_nombre["manual.md"]["commitSha"] is None

    # Segundo sync sin cambios en GitHub -> modo sin_cambios y solo 1 pedido (/branches/main).
    fake.pedidos.clear()
    segundo = client_integracion.post(
        "/api/repos/sync",
        headers=auth_headers("omint"),
        json={"repo": "org/manuales"},
    )

    assert segundo.status_code == 200
    assert segundo.json() == {
        "repo": "org/manuales",
        "branch": "main",
        "folder": "docs",
        "commitSha": SHA_1,
        "mode": "sin_cambios",
        "nuevos": 0,
        "actualizados": 0,
        "sinCambios": 0,
        "borrados": 0,
        "erroresCount": 0,
        "errores": [],
    }
    assert len(fake.pedidos) == 1
    assert "/branches/main" in fake.pedidos[0]


@pytest.mark.integracion
def test_post_repos_sync_otro_cliente_no_puede_sincronizar_repo_ajeno_404(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Otro cliente recibe 404 REPO_NOT_FOUND sin llamar a GitHub ni crear documentos."""
    crear_cliente("demo", "Demo")
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {"omint": [RepoConfig(repo="org/manuales", rama="main", carpeta="docs")]},
    )
    fake = GitHubFalso(head=SHA_1, commits={SHA_1: {"docs/guia.md": MD_GUIA_V1}})
    _inyectar_github_falso(monkeypatch, fake)

    respuesta = client_integracion.post(
        "/api/repos/sync",
        headers=auth_headers("demo"),
        json={"repo": "org/manuales"},
    )

    assert respuesta.status_code == 404
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "REPO_NOT_FOUND"
    assert "omint" not in cuerpo["mensaje"]
    assert fake.pedidos == []
    docs = db_integracion.scalars(select(Document)).all()
    assert docs == []


@pytest.mark.integracion
def test_post_repos_sync_lock_activo_responde_409_sync_in_progress(
    client_integracion: TestClient,
    engine_integracion: Engine,
    auth_headers: Callable[..., dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si otro proceso tiene el advisory lock del repo, el endpoint responde 409 SYNC_IN_PROGRESS."""
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {"omint": [RepoConfig(repo="Org/Manuales", rama="main", carpeta="docs")]},
    )
    fake = GitHubFalso(head=SHA_1, commits={SHA_1: {"docs/guia.md": MD_GUIA_V1}})
    _inyectar_github_falso(monkeypatch, fake)

    clave = "github_sync:omint:org/manuales"
    conn_externa = engine_integracion.connect()
    try:
        tomado = conn_externa.execute(
            text("SELECT pg_try_advisory_lock(hashtext(:clave))"),
            {"clave": clave},
        ).scalar()
        conn_externa.commit()
        assert tomado is True

        respuesta = client_integracion.post(
            "/api/repos/sync",
            headers=auth_headers("omint"),
            json={"repo": "Org/Manuales"},
        )

        assert respuesta.status_code == 409
        cuerpo = respuesta.json()
        assert set(cuerpo) == {"error", "mensaje"}
        assert cuerpo["error"] == "SYNC_IN_PROGRESS"
        assert fake.pedidos == []
    finally:
        try:
            conn_externa.execute(
                text("SELECT pg_advisory_unlock(hashtext(:clave))"),
                {"clave": clave},
            )
            conn_externa.commit()
        finally:
            conn_externa.close()
