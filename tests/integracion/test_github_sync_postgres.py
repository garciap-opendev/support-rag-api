"""Integración (PostgreSQL + pgvector): sincronización de repos de GitHub (M2-17).

Usa un GitHub falso en memoria servido por `httpx.MockTransport` (sin internet ni Neon).
"""

from collections.abc import Callable
import logging
from urllib.parse import unquote

import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models import Chunk, Cliente, Document
from app.services.github_sync import (
    ClienteGitHub,
    ClienteGitLab,
    GitHubError,
    GitLabError,
    SyncEnCursoError,
    sincronizar_repo,
)
from app.services.ingestion import ingest_markdown_document, ingest_repo_document
from app.services.repositorios import estado_repos
from tests.test_github_sync import PDF_V1, PDF_V2

SHA_1 = "a" * 40
SHA_2 = "b" * 40
SHA_3 = "c" * 40
TOKEN_SECRETO = "ghp_token_integracion_secreto_987654321"

MD_GUIA_V1 = (
    "# Guía de afiliados\n\n"
    "Versión uno de la guía.\n\n"
    "## Altas\n\n"
    "Completar el formulario de alta.\n"
).encode("utf-8")

MD_GUIA_V2 = (
    "# Guía de afiliados\n\n"
    "Versión dos actualizada de la guía.\n\n"
    "## Altas\n\n"
    "Completar el formulario digital.\n\n"
    "## Bajas\n\n"
    "Solicitar la baja desde el portal.\n"
).encode("utf-8")

MD_FAQ = "# Preguntas frecuentes\n\nRespuestas rápidas de soporte.\n".encode("utf-8")
MD_VIEJO = "# Manual viejo\n\nContenido que luego se elimina.\n".encode("utf-8")
MD_RENOMBRADO = "# Procedimiento\n\nEste archivo va a cambiar de nombre.\n".encode("utf-8")
MD_NUEVO = "# Novedades\n\nDocumento agregado en el segundo commit.\n".encode("utf-8")


class GitHubFalso:
    """Servidor GitHub en memoria sobre `httpx.MockTransport` para tests de integración."""

    def __init__(
        self,
        *,
        commits: dict[str, dict[str, bytes]],
        rama: str = "main",
        head: str,
        compare_status: str = "ahead",
        compare_files: list[dict[str, str]] | None = None,
        truncated_commits: set[str] | None = None,
        fallar_tree_status: int | None = None,
        fallar_todo_status: int | None = None,
        fallar_paths: dict[str, int] | None = None,
    ) -> None:
        self.commits = commits
        self.rama = rama
        self.head = head
        self.compare_status = compare_status
        self.compare_files = compare_files
        self.truncated_commits = truncated_commits or set()
        self.fallar_tree_status = fallar_tree_status
        self.fallar_todo_status = fallar_todo_status
        self.fallar_paths = dict(fallar_paths) if fallar_paths else {}
        self.pedidos: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        ruta = request.url.path
        self.pedidos.append(f"{request.method} {ruta}")

        if self.fallar_todo_status is not None:
            return httpx.Response(
                self.fallar_todo_status,
                headers=(
                    {"X-RateLimit-Remaining": "0"}
                    if self.fallar_todo_status == 403
                    else {}
                ),
                json={"message": "forced error"},
            )

        if "/branches/" in ruta:
            return httpx.Response(200, json={"commit": {"sha": self.head}})

        if "/git/trees/" in ruta:
            if self.fallar_tree_status is not None:
                return httpx.Response(
                    self.fallar_tree_status, json={"message": "server error"}
                )
            sha = ruta.rsplit("/", 1)[-1]
            if sha in self.truncated_commits:
                return httpx.Response(200, json={"truncated": True, "tree": []})
            archivos = self.commits.get(sha, {})
            tree = [{"path": p, "type": "blob"} for p in sorted(archivos)]
            return httpx.Response(200, json={"truncated": False, "tree": tree})

        if "/compare/" in ruta:
            if self.compare_files is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(
                200,
                json={"status": self.compare_status, "files": self.compare_files},
            )

        if "/contents/" in ruta:
            sha = request.url.params.get("ref", "")
            path_raw = ruta.split("/contents/", 1)[1]
            path = unquote(path_raw)
            if path in self.fallar_paths:
                return httpx.Response(
                    self.fallar_paths[path], json={"message": "forced file error"}
                )
            archivos = self.commits.get(sha, {})
            if path not in archivos:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, content=archivos[path])

        return httpx.Response(404, json={"message": "Unknown route"})

    def cliente(self, *, token: str | SecretStr | None = None) -> ClienteGitHub:
        return ClienteGitHub(token=token, transport=httpx.MockTransport(self.handler))


def _docs_repo(db: Session, client_id: str, repo: str) -> dict[str, Document]:
    db.expire_all()
    docs = db.scalars(
        select(Document).where(
            Document.client_id == client_id,
            Document.source == "github",
            Document.repo == repo,
        )
    ).all()
    return {doc.path: doc for doc in docs if doc.path is not None}


def _contar_chunks_doc(db: Session, document_id) -> int:
    return (
        db.scalar(select(func.count(Chunk.id)).where(Chunk.document_id == document_id))
        or 0
    )


@pytest.mark.integracion
def test_primer_sync_completo_y_segundo_sync_sin_cambios(
    db_integracion: Session,
) -> None:
    fake = GitHubFalso(
        head=SHA_1,
        commits={
            SHA_1: {
                "docs/guia.md": MD_GUIA_V1,
                "docs/FAQ.MD": MD_FAQ,
                "docs/imagen.png": b"\x89PNG\r\n",
                "docs2/fuera.md": MD_NUEVO,
                "README.md": MD_NUEVO,
            }
        },
    )

    with fake.cliente() as gh:
        primero = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="/docs/", github=gh
        )

    assert primero.modo == "completo"
    assert primero.commit_sha == SHA_1
    assert primero.nuevos == 2
    assert primero.actualizados == 0
    assert primero.sin_cambios == 0
    assert primero.borrados == 0
    assert primero.errores == []

    docs = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs.keys()) == {"docs/guia.md", "docs/FAQ.MD"}
    assert all(doc.commit_sha == SHA_1 for doc in docs.values())
    assert all(_contar_chunks_doc(db_integracion, doc.id) >= 1 for doc in docs.values())

    # Segundo sync al mismo commit: modo sin_cambios y sin pedir árbol/compare/contents.
    fake.pedidos.clear()
    with fake.cliente() as gh:
        segundo = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    assert segundo.modo == "sin_cambios"
    assert segundo.commit_sha == SHA_1
    assert segundo.nuevos == 0
    assert segundo.actualizados == 0
    assert segundo.sin_cambios == 0
    assert segundo.borrados == 0
    assert segundo.errores == []
    assert len(fake.pedidos) == 1
    assert "/branches/main" in fake.pedidos[0]
    assert not any("/contents/" in p for p in fake.pedidos)
    assert not any("/git/trees/" in p for p in fake.pedidos)
    assert not any("/compare/" in p for p in fake.pedidos)


@pytest.mark.integracion
def test_sync_compare_agrega_modifica_borra_renombra_y_actualiza_commit_sha(
    db_integracion: Session,
) -> None:
    commits = {
        SHA_1: {
            "docs/guia.md": MD_GUIA_V1,
            "docs/faq.md": MD_FAQ,
            "docs/viejo.md": MD_VIEJO,
            "docs/proc-old.md": MD_RENOMBRADO,
        },
        SHA_2: {
            "docs/guia.md": MD_GUIA_V2,
            "docs/faq.md": MD_FAQ,
            "docs/proc-new.md": MD_RENOMBRADO,
            "docs/nuevo.md": MD_NUEVO,
        },
    }
    fake = GitHubFalso(head=SHA_1, commits=commits)
    with fake.cliente() as gh:
        sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    docs_v1 = _docs_repo(db_integracion, "omint", "org/manuales")
    id_guia = docs_v1["docs/guia.md"].id
    id_viejo = docs_v1["docs/viejo.md"].id
    id_proc_old = docs_v1["docs/proc-old.md"].id

    fake.head = SHA_2
    fake.compare_status = "ahead"
    fake.compare_files = [
        {"filename": "docs/guia.md", "status": "modified"},
        {"filename": "docs/nuevo.md", "status": "added"},
        {"filename": "docs/viejo.md", "status": "removed"},
        {
            "filename": "docs/proc-new.md",
            "status": "renamed",
            "previous_filename": "docs/proc-old.md",
        },
        {"filename": "README.md", "status": "modified"},
    ]

    with fake.cliente() as gh:
        resumen = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    assert resumen.modo == "compare"
    assert resumen.commit_sha == SHA_2
    assert resumen.nuevos == 2  # nuevo.md + proc-new.md
    assert resumen.actualizados == 1  # guia.md
    assert resumen.borrados == 2  # viejo.md + proc-old.md
    assert resumen.sin_cambios == 0
    assert resumen.errores == []

    docs_v2 = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs_v2.keys()) == {
        "docs/guia.md",
        "docs/faq.md",
        "docs/nuevo.md",
        "docs/proc-new.md",
    }
    assert docs_v2["docs/guia.md"].id == id_guia
    assert "Versión dos" in docs_v2["docs/guia.md"].content
    assert _contar_chunks_doc(db_integracion, id_guia) == 3
    assert _contar_chunks_doc(db_integracion, id_viejo) == 0
    assert _contar_chunks_doc(db_integracion, id_proc_old) == 0
    # Todos los docs del repo (incluso faq.md no tocado) quedan con el commit_sha nuevo.
    assert all(doc.commit_sha == SHA_2 for doc in docs_v2.values())


@pytest.mark.integracion
@pytest.mark.parametrize("caso_falla", ["truncado", "error_500"])
def test_arbol_truncado_o_falla_github_en_completo_no_borra_nada(
    db_integracion: Session,
    caso_falla: str,
) -> None:
    fake = GitHubFalso(
        head=SHA_1,
        commits={SHA_1: {"docs/guia.md": MD_GUIA_V1, "docs/faq.md": MD_FAQ}},
    )
    with fake.cliente() as gh:
        sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    # Forzamos caída a modo completo (compare 404 porque compare_files es None).
    fake.head = SHA_2
    fake.compare_files = None
    if caso_falla == "truncado":
        fake.truncated_commits = {SHA_2}
    else:
        fake.fallar_tree_status = 500

    with fake.cliente() as gh:
        with pytest.raises(GitHubError):
            sincronizar_repo(
                db_integracion,
                "omint",
                "org/manuales",
                "main",
                carpeta="docs",
                github=gh,
            )

    docs = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs.keys()) == {"docs/guia.md", "docs/faq.md"}
    assert all(doc.commit_sha == SHA_1 for doc in docs.values())
    assert all(_contar_chunks_doc(db_integracion, doc.id) >= 1 for doc in docs.values())


@pytest.mark.integracion
def test_error_en_un_archivo_no_frena_el_resto_y_siguiente_sync_reintenta_completo(
    db_integracion: Session,
) -> None:
    commits = {
        SHA_1: {
            "docs/guia.md": MD_GUIA_V1,
            "docs/faq.md": MD_FAQ,
        },
        SHA_2: {
            "docs/guia.md": MD_GUIA_V2,
            "docs/faq.md": MD_FAQ,
            "docs/vacio.md": b"   \n\n  ",
        },
    }
    fake = GitHubFalso(head=SHA_1, commits=commits)
    with fake.cliente() as gh:
        sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    fake.head = SHA_2
    fake.compare_status = "ahead"
    fake.compare_files = [
        {"filename": "docs/guia.md", "status": "modified"},
        {"filename": "docs/vacio.md", "status": "added"},
    ]

    with fake.cliente() as gh:
        con_error = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    assert con_error.modo == "compare"
    assert con_error.actualizados == 1
    assert len(con_error.errores) == 1
    assert con_error.errores[0].path == "docs/vacio.md"

    # Con errores, commit_sha queda en None en todos los docs del repo para forzar completo.
    docs_con_error = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs_con_error.keys()) == {"docs/guia.md", "docs/faq.md"}
    assert all(doc.commit_sha is None for doc in docs_con_error.values())
    assert "docs/vacio.md" not in docs_con_error

    # En el próximo sync se ve commit_sha NULL -> cae a modo completo y reintenta.
    commits[SHA_2]["docs/vacio.md"] = MD_NUEVO
    with fake.cliente() as gh:
        reintento = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    assert reintento.modo == "completo"
    assert reintento.nuevos == 1
    assert reintento.sin_cambios == 2
    assert reintento.errores == []

    docs_final = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs_final.keys()) == {"docs/guia.md", "docs/faq.md", "docs/vacio.md"}
    assert all(doc.commit_sha == SHA_2 for doc in docs_final.values())


@pytest.mark.integracion
def test_compare_con_archivo_nuevo_fallido_deja_commit_none_y_reintenta_en_completo(
    db_integracion: Session,
) -> None:
    commits = {
        SHA_1: {"docs/guia.md": MD_GUIA_V1},
        SHA_2: {
            "docs/guia.md": MD_GUIA_V2,
            "docs/nuevo.md": MD_NUEVO,
        },
    }
    fake = GitHubFalso(head=SHA_1, commits=commits)
    with fake.cliente() as gh:
        sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    fake.head = SHA_2
    fake.compare_status = "ahead"
    fake.compare_files = [
        {"filename": "docs/guia.md", "status": "modified"},
        {"filename": "docs/nuevo.md", "status": "added"},
    ]
    fake.fallar_paths = {"docs/nuevo.md": 500}

    with fake.cliente() as gh:
        con_error = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    assert con_error.modo == "compare"
    assert con_error.actualizados == 1
    assert con_error.nuevos == 0
    assert len(con_error.errores) == 1
    assert con_error.errores[0].path == "docs/nuevo.md"

    docs_tras_error = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs_tras_error.keys()) == {"docs/guia.md"}
    assert "Versión dos" in docs_tras_error["docs/guia.md"].content
    assert docs_tras_error["docs/guia.md"].commit_sha is None

    # Sin cambiar el head y con la descarga funcionando, el siguiente sync es completo y lo crea.
    fake.fallar_paths.clear()
    with fake.cliente() as gh:
        reintento = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    assert reintento.modo == "completo"
    assert reintento.nuevos == 1
    assert reintento.sin_cambios == 1
    assert reintento.errores == []

    docs_final = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs_final.keys()) == {"docs/guia.md", "docs/nuevo.md"}
    assert all(doc.commit_sha == SHA_2 for doc in docs_final.values())


@pytest.mark.integracion
def test_primer_sync_con_error_de_descarga_deja_commit_none_y_reintenta_completo(
    db_integracion: Session,
) -> None:
    fake = GitHubFalso(
        head=SHA_1,
        commits={
            SHA_1: {
                "docs/guia.md": MD_GUIA_V1,
                "docs/nuevo.md": MD_NUEVO,
            }
        },
        fallar_paths={"docs/nuevo.md": 500},
    )

    with fake.cliente() as gh:
        primero = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    assert primero.modo == "completo"
    assert primero.nuevos == 1
    assert len(primero.errores) == 1
    assert primero.errores[0].path == "docs/nuevo.md"

    docs_tras_error = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs_tras_error.keys()) == {"docs/guia.md"}
    assert docs_tras_error["docs/guia.md"].commit_sha is None

    fake.fallar_paths.clear()
    with fake.cliente() as gh:
        segundo = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    assert segundo.modo == "completo"
    assert segundo.nuevos == 1
    assert segundo.sin_cambios == 1
    assert segundo.errores == []

    docs_final = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs_final.keys()) == {"docs/guia.md", "docs/nuevo.md"}
    assert all(doc.commit_sha == SHA_1 for doc in docs_final.values())


@pytest.mark.integracion
def test_borrado_no_toca_uploads_otro_repo_ni_otro_cliente(
    db_integracion: Session,
    crear_cliente: Callable[..., Cliente],
) -> None:
    crear_cliente("demo", "Demo")

    upload = ingest_markdown_document(
        db=db_integracion,
        client_id="omint",
        filename="guia.md",
        file_bytes=MD_GUIA_V1,
    )
    otro_repo = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/otro-repo",
        path="docs/guia.md",
        commit_sha=SHA_1,
        file_bytes=MD_GUIA_V1,
    )
    otro_cliente = ingest_repo_document(
        db=db_integracion,
        client_id="demo",
        repo="org/manuales",
        path="docs/guia.md",
        commit_sha=SHA_1,
        file_bytes=MD_GUIA_V1,
    )

    fake = GitHubFalso(
        head=SHA_1,
        commits={
            SHA_1: {"docs/guia.md": MD_GUIA_V1, "docs/faq.md": MD_FAQ},
            SHA_2: {"docs/faq.md": MD_FAQ},
        },
    )
    with fake.cliente() as gh:
        sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    # Borrado en modo completo (compare 404).
    fake.head = SHA_2
    fake.compare_files = None
    with fake.cliente() as gh:
        resumen = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )

    assert resumen.modo == "completo"
    assert resumen.borrados == 1

    docs_omint = _docs_repo(db_integracion, "omint", "org/manuales")
    assert set(docs_omint.keys()) == {"docs/faq.md"}

    db_integracion.expire_all()
    assert db_integracion.get(Document, upload.document_id) is not None
    assert _contar_chunks_doc(db_integracion, upload.document_id) >= 1
    assert db_integracion.get(Document, otro_repo.document_id) is not None
    assert _contar_chunks_doc(db_integracion, otro_repo.document_id) >= 1
    assert db_integracion.get(Document, otro_cliente.document_id) is not None
    assert _contar_chunks_doc(db_integracion, otro_cliente.document_id) >= 1


@pytest.mark.integracion
def test_advisory_lock_evita_sync_concurrente_y_se_libera_al_terminar(
    db_integracion: Session,
    engine_integracion: Engine,
) -> None:
    clave = "github_sync:omint:org/manuales"
    fake = GitHubFalso(
        head=SHA_1,
        commits={SHA_1: {"docs/guia.md": MD_GUIA_V1}},
    )

    conn_externa = engine_integracion.connect()
    try:
        tomado = conn_externa.execute(
            text("SELECT pg_try_advisory_lock(hashtext(:clave))"),
            {"clave": clave},
        ).scalar()
        conn_externa.commit()
        assert tomado is True

        with fake.cliente() as gh:
            with pytest.raises(SyncEnCursoError):
                sincronizar_repo(
                    db_integracion,
                    "omint",
                    "Org/Manuales",
                    "main",
                    carpeta="docs",
                    github=gh,
                )

        assert fake.pedidos == []
        assert _docs_repo(db_integracion, "omint", "Org/Manuales") == {}
    finally:
        try:
            conn_externa.execute(
                text("SELECT pg_advisory_unlock(hashtext(:clave))"),
                {"clave": clave},
            )
            conn_externa.commit()
        finally:
            conn_externa.close()

    # Una vez liberado el lock externo, el sync corre y libera su lock al terminar.
    with fake.cliente() as gh:
        resumen = sincronizar_repo(
            db_integracion, "omint", "org/manuales", "main", carpeta="docs", github=gh
        )
    assert resumen.nuevos == 1

    with engine_integracion.connect() as conn_check:
        libre = conn_check.execute(
            text("SELECT pg_try_advisory_lock(hashtext(:clave))"),
            {"clave": clave},
        ).scalar()
        assert libre is True
        conn_check.execute(
            text("SELECT pg_advisory_unlock(hashtext(:clave))"),
            {"clave": clave},
        )
        conn_check.commit()


@pytest.mark.integracion
def test_token_no_aparece_en_logs_ni_en_errores(
    db_integracion: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_ok = GitHubFalso(
        head=SHA_1,
        commits={SHA_1: {"docs/guia.md": MD_GUIA_V1}},
    )

    with caplog.at_level(logging.DEBUG):
        with fake_ok.cliente(token=SecretStr(TOKEN_SECRETO)) as gh:
            sincronizar_repo(
                db_integracion,
                "omint",
                "org/manuales",
                "main",
                carpeta="docs",
                github=gh,
            )

    logs_ok = "\n".join(r.getMessage() for r in caplog.records)
    assert TOKEN_SECRETO not in logs_ok
    assert "Sync GitHub" in logs_ok
    assert "Versión uno de la guía" not in logs_ok

    fake_err = GitHubFalso(head=SHA_2, commits={}, fallar_todo_status=401)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        with fake_err.cliente(token=SecretStr(TOKEN_SECRETO)) as gh:
            with pytest.raises(GitHubError) as exc_info:
                sincronizar_repo(
                    db_integracion,
                    "omint",
                    "org/manuales",
                    "main",
                    carpeta="docs",
                    github=gh,
                )

    assert TOKEN_SECRETO not in str(exc_info.value)
    logs_err = "\n".join(r.getMessage() for r in caplog.records)
    assert TOKEN_SECRETO not in logs_err


class GitLabFalso:
    """Servidor GitLab API v4 en memoria sobre `httpx.MockTransport` para tests de integración."""

    def __init__(
        self,
        *,
        commits: dict[str, dict[str, bytes]],
        head: str,
        compare_diffs: list[dict[str, object]] | None = None,
        tamano_pagina: int = 2,
    ) -> None:
        self.commits = commits
        self.head = head
        self.compare_diffs = compare_diffs
        self.tamano_pagina = tamano_pagina
        self.pedidos: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        raw_path = request.url.raw_path.decode("ascii").split("?", 1)[0]
        self.pedidos.append(f"{request.method} {raw_path}")

        if "/repository/branches/" in raw_path:
            return httpx.Response(200, json={"commit": {"id": self.head}})

        if raw_path.endswith("/repository/tree"):
            sha = request.url.params.get("ref", "")
            pagina = int(request.url.params.get("page", "1"))
            archivos = sorted(self.commits.get(sha, {}).keys())
            inicio = (pagina - 1) * self.tamano_pagina
            fin = inicio + self.tamano_pagina
            next_page = str(pagina + 1) if fin < len(archivos) else ""
            tree = [{"path": p, "type": "blob"} for p in archivos[inicio:fin]]
            return httpx.Response(200, headers={"X-Next-Page": next_page}, json=tree)

        if raw_path.endswith("/repository/compare"):
            if self.compare_diffs is None:
                return httpx.Response(404, json={"message": "404 Ref Not Found"})
            return httpx.Response(
                200,
                json={"compare_timeout": False, "diffs": self.compare_diffs},
            )

        if "/repository/files/" in raw_path and raw_path.endswith("/raw"):
            sha = request.url.params.get("ref", "")
            parte_archivo = raw_path.split("/repository/files/", 1)[1].removesuffix("/raw")
            path = unquote(parte_archivo)
            archivos = self.commits.get(sha, {})
            if path not in archivos:
                return httpx.Response(404, json={"message": "404 File Not Found"})
            return httpx.Response(200, content=archivos[path])

        return httpx.Response(404, json={"message": "Unknown route"})

    def cliente(self, *, token: str | SecretStr | None = None) -> ClienteGitLab:
        return ClienteGitLab(token=token, transport=httpx.MockTransport(self.handler))


@pytest.mark.integracion
def test_gitlab_sync_completo_sin_cambios_compare_y_aislamiento_postgres(
    db_integracion: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sync GitLab con subgrupo, MD+PDF, source='gitlab', estado_repos y aislamiento vs GitHub."""
    token_gl = "glpat-token_integracion_secreto_123456"
    doc_github = ingest_repo_document(
        db=db_integracion,
        client_id="omint",
        repo="org/manuales-gh",
        path="docs/guia.md",
        commit_sha=SHA_1,
        file_bytes=MD_GUIA_V1,
        source="github",
    )
    upload = ingest_markdown_document(
        db=db_integracion,
        client_id="omint",
        filename="subido.md",
        file_bytes=MD_GUIA_V1,
    )

    repo_gl = "grupo/subgrupo/manuales-gl"
    fake = GitLabFalso(
        head=SHA_1,
        commits={
            SHA_1: {
                "docs/guia.md": MD_GUIA_V1,
                "docs/manual.pdf": PDF_V1,
                "docs/viejo.md": MD_VIEJO,
                "docs/proc-old.md": MD_RENOMBRADO,
                "README.md": MD_NUEVO,
            },
            SHA_2: {
                "docs/guia.md": MD_GUIA_V2,
                "docs/manual.pdf": PDF_V2,
                "docs/proc-new.md": MD_RENOMBRADO,
                "docs/nuevo.md": MD_NUEVO,
            },
        },
    )

    with caplog.at_level(logging.INFO):
        with fake.cliente(token=SecretStr(token_gl)) as gl:
            primero = sincronizar_repo(
                db_integracion,
                "omint",
                repo_gl,
                "main",
                carpeta="docs",
                proveedor="gitlab",
                cliente=gl,
            )

    assert primero.modo == "completo"
    assert primero.nuevos == 4
    assert primero.errores == []
    assert token_gl not in caplog.text

    db_integracion.expire_all()
    docs_gl_v1 = {
        doc.path: doc
        for doc in db_integracion.scalars(
            select(Document).where(
                Document.client_id == "omint",
                Document.source == "gitlab",
                Document.repo == repo_gl,
            )
        ).all()
        if doc.path is not None
    }
    assert set(docs_gl_v1.keys()) == {
        "docs/guia.md",
        "docs/manual.pdf",
        "docs/viejo.md",
        "docs/proc-old.md",
    }
    assert all(doc.source == "gitlab" for doc in docs_gl_v1.values())
    assert all(doc.commit_sha == SHA_1 for doc in docs_gl_v1.values())
    id_pdf = docs_gl_v1["docs/manual.pdf"].id

    # Segundo sync -> sin_cambios.
    fake.pedidos.clear()
    with fake.cliente() as gl:
        segundo = sincronizar_repo(
            db_integracion,
            "omint",
            repo_gl,
            "main",
            carpeta="docs",
            proveedor="gitlab",
            cliente=gl,
        )
    assert segundo.modo == "sin_cambios"
    assert len(fake.pedidos) == 1

    # Tercer sync -> compare (actualiza MD y PDF, agrega, borra y renombra).
    fake.head = SHA_2
    fake.compare_diffs = [
        {
            "old_path": "docs/guia.md",
            "new_path": "docs/guia.md",
            "new_file": False,
            "renamed_file": False,
            "deleted_file": False,
        },
        {
            "old_path": "docs/manual.pdf",
            "new_path": "docs/manual.pdf",
            "new_file": False,
            "renamed_file": False,
            "deleted_file": False,
        },
        {
            "old_path": "docs/nuevo.md",
            "new_path": "docs/nuevo.md",
            "new_file": True,
            "renamed_file": False,
            "deleted_file": False,
        },
        {
            "old_path": "docs/viejo.md",
            "new_path": "docs/viejo.md",
            "new_file": False,
            "renamed_file": False,
            "deleted_file": True,
        },
        {
            "old_path": "docs/proc-old.md",
            "new_path": "docs/proc-new.md",
            "new_file": False,
            "renamed_file": True,
            "deleted_file": False,
        },
    ]
    with fake.cliente() as gl:
        tercero = sincronizar_repo(
            db_integracion,
            "omint",
            repo_gl,
            "main",
            carpeta="docs",
            proveedor="gitlab",
            cliente=gl,
        )

    assert tercero.modo == "compare"
    assert tercero.nuevos == 2
    assert tercero.actualizados == 2
    assert tercero.borrados == 2
    assert tercero.errores == []

    db_integracion.expire_all()
    docs_gl_v2 = {
        doc.path: doc
        for doc in db_integracion.scalars(
            select(Document).where(
                Document.client_id == "omint",
                Document.source == "gitlab",
                Document.repo == repo_gl,
            )
        ).all()
        if doc.path is not None
    }
    assert set(docs_gl_v2.keys()) == {
        "docs/guia.md",
        "docs/manual.pdf",
        "docs/proc-new.md",
        "docs/nuevo.md",
    }
    assert docs_gl_v2["docs/manual.pdf"].id == id_pdf
    assert _contar_chunks_doc(db_integracion, id_pdf) == 3
    assert all(doc.commit_sha == SHA_2 for doc in docs_gl_v2.values())

    # Aislamiento: ni GitHub ni upload fueron tocados, y estado_repos reporta ambos proveedores.
    assert db_integracion.get(Document, doc_github.document_id) is not None
    assert _contar_chunks_doc(db_integracion, doc_github.document_id) >= 1
    assert db_integracion.get(Document, upload.document_id) is not None

    estados = estado_repos(db_integracion, "omint", ["org/manuales-gh", repo_gl])
    assert estados["org/manuales-gh"].documentos == 1
    assert estados["org/manuales-gh"].ultimo_commit_sha == SHA_1
    assert estados[repo_gl].documentos == 4
    assert estados[repo_gl].ultimo_commit_sha == SHA_2
