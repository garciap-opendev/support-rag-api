"""Integración (PostgreSQL): unicidad de documentos compatible con GitHub (M2-03)."""

from collections.abc import Callable
import hashlib
from uuid import UUID

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Document

MD_COMPARTIDO = (
    "# Guía de soporte\n\n"
    "Introducción general del procedimiento.\n\n"
    "## Paso a paso\n\n"
    "Verificá los datos del cliente antes de cerrar el ticket.\n"
).encode("utf-8")

MD_INICIAL = (
    "# Documento inicial\n\n"
    "Contenido original del archivo subido por el usuario.\n"
).encode("utf-8")


def _crear_doc_github(
    db: Session,
    *,
    client_id: str = "omint",
    repo: str = "org/docs",
    path: str = "docs/guia.md",
    contenido: bytes = MD_COMPARTIDO,
    filename: str = "guia.md",
) -> Document:
    """Inserta un Document con source='github' directamente en PostgreSQL."""
    doc = Document(
        client_id=client_id,
        filename=filename,
        file_hash=hashlib.sha256(contenido).hexdigest(),
        content=contenido.decode("utf-8"),
        source="github",
        repo=repo,
        path=path,
        commit_sha="a" * 40,
    )
    db.add(doc)
    db.commit()
    return doc


@pytest.mark.integracion
def test_mismo_contenido_upload_y_github_se_guardan_ambos(
    db_integracion: Session,
) -> None:
    """Un upload y un doc de GitHub del mismo cliente pueden tener el mismo file_hash."""
    file_hash = hashlib.sha256(MD_COMPARTIDO).hexdigest()

    doc_upload = Document(
        client_id="omint",
        filename="guia.md",
        file_hash=file_hash,
        content=MD_COMPARTIDO.decode("utf-8"),
        source="upload",
    )
    doc_github = Document(
        client_id="omint",
        filename="guia.md",
        file_hash=file_hash,
        content=MD_COMPARTIDO.decode("utf-8"),
        source="github",
        repo="org/docs",
        path="docs/guia.md",
        commit_sha="a" * 40,
    )
    db_integracion.add_all([doc_upload, doc_github])
    db_integracion.commit()

    docs = db_integracion.scalars(
        select(Document)
        .where(Document.client_id == "omint", Document.file_hash == file_hash)
        .order_by(Document.source)
    ).all()
    assert [(d.source, d.repo, d.path) for d in docs] == [
        ("github", "org/docs", "docs/guia.md"),
        ("upload", None, None),
    ]


@pytest.mark.integracion
def test_mismo_contenido_github_en_distintos_repos_y_distintos_paths(
    db_integracion: Session,
) -> None:
    """GitHub permite el mismo contenido en dos repos distintos y en dos paths del mismo repo."""
    file_hash = hashlib.sha256(MD_COMPARTIDO).hexdigest()

    _crear_doc_github(
        db_integracion, repo="org/repo-a", path="README.md", contenido=MD_COMPARTIDO
    )
    _crear_doc_github(
        db_integracion, repo="org/repo-b", path="README.md", contenido=MD_COMPARTIDO
    )
    _crear_doc_github(
        db_integracion, repo="org/repo-a", path="docs/README.md", contenido=MD_COMPARTIDO
    )

    docs = db_integracion.scalars(
        select(Document).where(
            Document.client_id == "omint", Document.file_hash == file_hash
        )
    ).all()
    assert len(docs) == 3
    assert {(d.repo, d.path) for d in docs} == {
        ("org/repo-a", "README.md"),
        ("org/repo-a", "docs/README.md"),
        ("org/repo-b", "README.md"),
    }


@pytest.mark.integracion
def test_mismo_client_repo_path_duplicado_falla_con_indice_github(
    db_integracion: Session,
) -> None:
    """Insertar el mismo (client_id, repo, path) dos veces viola uq_documents_client_repo_path."""
    _crear_doc_github(
        db_integracion,
        repo="org/repo-a",
        path="docs/guia.md",
        contenido=MD_INICIAL,
    )

    duplicado = Document(
        client_id="omint",
        filename="guia.md",
        file_hash=hashlib.sha256(MD_COMPARTIDO).hexdigest(),
        content=MD_COMPARTIDO.decode("utf-8"),
        source="github",
        repo="org/repo-a",
        path="docs/guia.md",
        commit_sha="b" * 40,
    )
    db_integracion.add(duplicado)
    with pytest.raises(IntegrityError, match="uq_documents_client_repo_path"):
        db_integracion.commit()
    db_integracion.rollback()


@pytest.mark.integracion
def test_post_upload_con_mismo_contenido_que_doc_github_crea_201_y_resubida_da_200(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    """POST de un upload con igual hash que un doc de GitHub devuelve 201 y re-subirlo da 200."""
    doc_github = _crear_doc_github(
        db_integracion,
        repo="org/docs",
        path="docs/guia.md",
        contenido=MD_COMPARTIDO,
    )

    primera_subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("guia.md", MD_COMPARTIDO, "text/markdown")},
    )
    assert primera_subida.status_code == 201
    cuerpo_primera = primera_subida.json()
    assert cuerpo_primera["alreadyIndexed"] is False
    assert cuerpo_primera["documentId"] != str(doc_github.id)

    # Re-subir el mismo upload sigue devolviendo 200 (alreadyIndexed) con el id del upload.
    segunda_subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("guia-copia.md", MD_COMPARTIDO, "text/markdown")},
    )
    assert segunda_subida.status_code == 200
    cuerpo_segunda = segunda_subida.json()
    assert cuerpo_segunda["alreadyIndexed"] is True
    assert cuerpo_segunda["documentId"] == cuerpo_primera["documentId"]
    assert cuerpo_segunda["documentId"] != str(doc_github.id)

    db_integracion.expire_all()
    total_docs = db_integracion.scalar(
        select(func.count(Document.id)).where(Document.client_id == "omint")
    )
    assert total_docs == 2


@pytest.mark.integracion
def test_put_upload_con_mismo_contenido_que_doc_github_actualiza_200(
    client_integracion: TestClient,
    db_integracion: Session,
    auth_headers: Callable[..., dict[str, str]],
) -> None:
    """PUT de un upload con igual contenido que un doc de GitHub responde 200, no 409."""
    doc_github = _crear_doc_github(
        db_integracion,
        repo="org/docs",
        path="docs/guia.md",
        contenido=MD_COMPARTIDO,
    )

    subida = client_integracion.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("inicial.md", MD_INICIAL, "text/markdown")},
    )
    assert subida.status_code == 201
    upload_id = UUID(subida.json()["documentId"])

    actualizacion = client_integracion.put(
        f"/api/documents/{upload_id}",
        headers=auth_headers("omint"),
        files={"file": ("guia.md", MD_COMPARTIDO, "text/markdown")},
    )
    assert actualizacion.status_code == 200
    cuerpo = actualizacion.json()
    assert cuerpo["documentId"] == str(upload_id)
    assert cuerpo["updated"] is True

    db_integracion.expire_all()
    doc_upload = db_integracion.get(Document, upload_id)
    doc_github_db = db_integracion.get(Document, doc_github.id)
    assert doc_upload is not None
    assert doc_github_db is not None
    hash_esperado = hashlib.sha256(MD_COMPARTIDO).hexdigest()
    assert doc_upload.source == "upload"
    assert doc_upload.file_hash == hash_esperado
    assert doc_github_db.source == "github"
    assert doc_github_db.file_hash == hash_esperado
