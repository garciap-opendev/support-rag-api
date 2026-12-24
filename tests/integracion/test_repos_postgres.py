"""Tests de integración de repositorios por cliente contra PostgreSQL (M2-15)."""

from collections.abc import Callable
from datetime import UTC, datetime
import hashlib
import logging

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.config import RepoConfig, settings
from app.models import Cliente, Document
from app.services.repositorios import (
    EstadoRepo,
    advertir_clientes_desconocidos,
    estado_repos,
)


def _insertar_documento(
    db: Session,
    *,
    client_id: str,
    filename: str,
    content: str,
    source: str,
    created_at: datetime,
    repo: str | None = None,
    path: str | None = None,
    commit_sha: str | None = None,
) -> Document:
    """Inserta un Document con `created_at` explícito para pruebas deterministas."""
    doc = Document(
        client_id=client_id,
        filename=filename,
        file_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        content=content,
        source=source,
        repo=repo,
        path=path,
        commit_sha=commit_sha,
        created_at=created_at,
    )
    db.add(doc)
    db.commit()
    return doc


@pytest.mark.integracion
def test_estado_repos_calcula_conteo_commit_y_fecha_con_aislamiento_y_max_2_consultas(
    db_integracion: Session,
    engine_integracion: Engine,
    crear_cliente: Callable[..., Cliente],
) -> None:
    """estado_repos cuenta solo source='github' del cliente y hace como máximo 2 consultas."""
    crear_cliente("demo", "Demo")

    t1 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 5, 14, 30, 0, tzinfo=UTC)
    t3 = datetime(2026, 12, 8, 9, 15, 0, tzinfo=UTC)
    t_demo = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    # Dos docs de GitHub para omint en org/docs (t2 es el más reciente).
    _insertar_documento(
        db_integracion,
        client_id="omint",
        filename="a.md",
        content="doc a",
        source="github",
        repo="org/docs",
        path="docs/a.md",
        commit_sha="1111111",
        created_at=t1,
    )
    _insertar_documento(
        db_integracion,
        client_id="omint",
        filename="b.md",
        content="doc b",
        source="github",
        repo="org/docs",
        path="docs/b.md",
        commit_sha="2222222",
        created_at=t2,
    )
    # Un doc de GitHub para omint en org/otro.
    _insertar_documento(
        db_integracion,
        client_id="omint",
        filename="c.md",
        content="doc c",
        source="github",
        repo="org/otro",
        path="README.md",
        commit_sha="3333333",
        created_at=t3,
    )
    # Un upload para omint (incluso si tuviera repo, source='upload' NO debe contar).
    _insertar_documento(
        db_integracion,
        client_id="omint",
        filename="manual.pdf",
        content="manual subido",
        source="upload",
        repo="org/docs",
        path=None,
        commit_sha="9999999",
        created_at=t_demo,
    )
    # Un doc de GitHub para otro cliente con el mismo repo (NO debe contar para omint).
    _insertar_documento(
        db_integracion,
        client_id="demo",
        filename="d.md",
        content="doc de demo",
        source="github",
        repo="org/docs",
        path="docs/d.md",
        commit_sha="ddddddd",
        created_at=t_demo,
    )

    consultas = 0

    def _contar_consulta(*_args: object) -> None:
        nonlocal consultas
        consultas += 1

    event.listen(engine_integracion, "before_cursor_execute", _contar_consulta)
    try:
        resultado = estado_repos(
            db_integracion, "omint", ["org/docs", "org/otro", "org/sin-docs"]
        )
    finally:
        event.remove(engine_integracion, "before_cursor_execute", _contar_consulta)

    assert consultas <= 2
    assert resultado == {
        "org/docs": EstadoRepo(
            documentos=2, ultimo_commit_sha="2222222", ultimo_sync_at=t2
        ),
        "org/otro": EstadoRepo(
            documentos=1, ultimo_commit_sha="3333333", ultimo_sync_at=t3
        ),
        "org/sin-docs": EstadoRepo(
            documentos=0, ultimo_commit_sha=None, ultimo_sync_at=None
        ),
    }


@pytest.mark.integracion
def test_advertir_clientes_desconocidos_contra_postgres(
    db_integracion: Session,
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Advierte para clientes inexistentes o inactivos en Postgres y no para los activos."""
    crear_cliente("baja", "Cliente Inactivo", activo=False)
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {
            "omint": [RepoConfig(repo="org/docs")],
            "baja": [RepoConfig(repo="org/baja")],
            "no-existe": [RepoConfig(repo="org/fantasma")],
        },
    )

    with caplog.at_level(logging.WARNING, logger="app.services.repositorios"):
        advertir_clientes_desconocidos(db_integracion)

    mensajes = [r.getMessage() for r in caplog.records]
    assert mensajes == [
        "REPOS_POR_CLIENTE: el cliente 'baja' no existe o está inactivo; sus repos se ignoran.",
        "REPOS_POR_CLIENTE: el cliente 'no-existe' no existe o está inactivo; sus repos se ignoran.",
    ]


@pytest.mark.integracion
def test_get_repos_http_devuelve_estado_real_y_aisla_clientes(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/repos devuelve el estado real desde Postgres respetando orden y aislamiento."""
    crear_cliente("demo", "Demo")

    t_viejo = datetime(2026, 12, 2, 8, 0, 0, tzinfo=UTC)
    t_nuevo = datetime(2026, 12, 9, 16, 45, 0, tzinfo=UTC)
    t_demo = datetime(2026, 12, 10, 11, 0, 0, tzinfo=UTC)

    _insertar_documento(
        db_integracion,
        client_id="omint",
        filename="intro.md",
        content="intro",
        source="github",
        repo="org/manuales",
        path="docs/intro.md",
        commit_sha="aaa111",
        created_at=t_viejo,
    )
    _insertar_documento(
        db_integracion,
        client_id="omint",
        filename="faq.md",
        content="faq",
        source="github",
        repo="org/manuales",
        path="docs/faq.md",
        commit_sha="bbb222",
        created_at=t_nuevo,
    )
    _insertar_documento(
        db_integracion,
        client_id="omint",
        filename="subido.pdf",
        content="pdf subido",
        source="upload",
        created_at=t_demo,
    )
    _insertar_documento(
        db_integracion,
        client_id="demo",
        filename="demo.md",
        content="demo doc",
        source="github",
        repo="org/manuales",
        path="docs/demo.md",
        commit_sha="ddd444",
        created_at=t_demo,
    )

    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {
            "omint": [
                RepoConfig(repo="org/manuales", rama="main", carpeta="docs"),
                RepoConfig(repo="org/sin-sync", rama="develop", activo=False),
            ],
            "demo": [
                RepoConfig(repo="org/manuales", rama="main"),
            ],
        },
    )

    resp_omint = client_integracion.get("/api/repos", headers=auth_headers("omint"))
    assert resp_omint.status_code == 200
    assert resp_omint.json() == [
        {
            "repo": "org/manuales",
            "branch": "main",
            "folder": "docs",
            "active": True,
            "documentsCount": 2,
            "lastCommitSha": "bbb222",
            "lastSyncAt": "2026-12-09T16:45:00Z",
        },
        {
            "repo": "org/sin-sync",
            "branch": "develop",
            "folder": None,
            "active": False,
            "documentsCount": 0,
            "lastCommitSha": None,
            "lastSyncAt": None,
        },
    ]

    resp_demo = client_integracion.get("/api/repos", headers=auth_headers("demo"))
    assert resp_demo.status_code == 200
    assert resp_demo.json() == [
        {
            "repo": "org/manuales",
            "branch": "main",
            "folder": None,
            "active": True,
            "documentsCount": 1,
            "lastCommitSha": "ddd444",
            "lastSyncAt": "2026-12-10T11:00:00Z",
        }
    ]
