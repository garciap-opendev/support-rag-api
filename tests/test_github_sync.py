"""Tests unitarios (sin base ni red) para el cliente y servicio de sync de GitHub (M2-17)."""

from collections.abc import Sequence
import json
import logging
from unittest.mock import MagicMock
from urllib.parse import unquote
from uuid import UUID, uuid4

import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy.sql.dml import Delete, Update

from app.config import settings
from app.models import Chunk, Cliente, Document
from app.services.github_sync import (
    ACCEPT_GITHUB_JSON,
    ACCEPT_GITHUB_RAW,
    GITHUB_API_VERSION,
    ArchivoCompare,
    ClienteGitHub,
    CompareNoDisponibleError,
    ErrorArchivo,
    GitHubError,
    ResultadoCompare,
    ResumenSync,
    SyncEnCursoError,
    esta_en_alcance,
    main,
    normalizar_carpeta,
    sincronizar_repo,
)
from app.services.ingestion import ResultadoIngestaRepo

SHA_1 = "1" * 40
SHA_2 = "2" * 40
TOKEN_SECRETO = "ghp_super_secreto_no_filtrar_1234567890"


def _db_con_commits(
    commits: list[str | None], *, lock_ok: bool = True
) -> tuple[MagicMock, MagicMock]:
    """Crea una sesión falsa y su conexión de lock con `commits` devueltos por `scalars().all()`."""
    db = MagicMock()
    conn_lock = MagicMock()
    conn_lock.execute.return_value.scalar.return_value = lock_ok
    db.get_bind.return_value.connect.return_value = conn_lock
    db.scalars.return_value.all.return_value = commits
    return db, conn_lock


# --- ClienteGitHub: headers, encoding y errores ------------------------------------------


def test_cliente_github_headers_sin_token() -> None:
    capturados: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        capturados.append(request)
        return httpx.Response(200, json={"commit": {"sha": SHA_1}})

    with ClienteGitHub(token=None, transport=httpx.MockTransport(handler)) as gh:
        sha = gh.ultimo_commit("org/docs", "main")

    assert sha == SHA_1
    assert len(capturados) == 1
    req = capturados[0]
    assert req.headers["accept"] == ACCEPT_GITHUB_JSON
    assert req.headers["x-github-api-version"] == GITHUB_API_VERSION
    assert "authorization" not in req.headers


@pytest.mark.parametrize("token_vacio", ["", "   ", SecretStr(""), SecretStr("  ")])
def test_cliente_github_token_vacio_no_envia_authorization(
    token_vacio: str | SecretStr,
) -> None:
    capturados: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        capturados.append(request)
        return httpx.Response(200, json={"commit": {"sha": SHA_1}})

    with ClienteGitHub(token=token_vacio, transport=httpx.MockTransport(handler)) as gh:
        gh.ultimo_commit("org/docs", "main")

    assert "authorization" not in capturados[0].headers


def test_cliente_github_headers_con_token_e_inyeccion_client() -> None:
    capturados: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        capturados.append(request)
        return httpx.Response(200, content=b"# Hola\n")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        gh = ClienteGitHub(token=SecretStr(TOKEN_SECRETO), client=http_client)
        raw = gh.contenido("org/docs", "README.md", SHA_1)
    finally:
        http_client.close()

    assert raw == b"# Hola\n"
    req = capturados[0]
    assert req.headers["accept"] == ACCEPT_GITHUB_RAW
    assert req.headers["x-github-api-version"] == GITHUB_API_VERSION
    assert req.headers["authorization"] == f"Bearer {TOKEN_SECRETO}"


def test_cliente_github_url_encoding_rama_y_path() -> None:
    rutas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        rutas.append(request.url.raw_path.decode("ascii"))
        if "/branches/" in request.url.path:
            return httpx.Response(200, json={"commit": {"sha": SHA_1}})
        return httpx.Response(200, content=b"# Doc\n")

    with ClienteGitHub(transport=httpx.MockTransport(handler)) as gh:
        gh.ultimo_commit("org/docs", "feature/m2-17 #1")
        gh.contenido("org/docs", "docs/guía rápida/faq #1.md", SHA_1)

    assert rutas[0] == "/repos/org/docs/branches/feature%2Fm2-17%20%231"
    assert (
        rutas[1]
        == f"/repos/org/docs/contents/docs/gu%C3%ADa%20r%C3%A1pida/faq%20%231.md?ref={SHA_1}"
    )


def test_cliente_github_arbol_filtra_blobs_y_rechaza_truncado() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("recursive") == "1"
        if SHA_2 in request.url.path:
            return httpx.Response(200, json={"truncated": True, "tree": []})
        return httpx.Response(
            200,
            json={
                "truncated": False,
                "tree": [
                    {"path": "docs", "type": "tree"},
                    {"path": "docs/guia.md", "type": "blob"},
                    {"path": "README.md", "type": "blob"},
                    {"path": "submodulo", "type": "commit"},
                ],
            },
        )

    with ClienteGitHub(transport=httpx.MockTransport(handler)) as gh:
        assert gh.arbol("org/docs", SHA_1) == ["docs/guia.md", "README.md"]
        with pytest.raises(GitHubError, match="truncado"):
            gh.arbol("org/docs", SHA_2)


def test_cliente_github_compare_404_lanza_compare_no_disponible() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    with ClienteGitHub(transport=httpx.MockTransport(handler)) as gh:
        with pytest.raises(CompareNoDisponibleError):
            gh.comparar("org/docs", SHA_1, SHA_2)


@pytest.mark.parametrize(
    ("status_code", "headers", "body", "texto_esperado"),
    [
        (401, {}, {"message": "Bad credentials"}, "401"),
        (
            403,
            {"X-RateLimit-Remaining": "0"},
            {"message": "API rate limit exceeded"},
            "límite de pedidos",
        ),
        (403, {}, {"message": "Forbidden"}, "403"),
        (500, {}, {"message": "Internal Server Error"}, "500"),
        (503, {}, {"message": "Service Unavailable"}, "503"),
    ],
)
def test_cliente_github_errores_http_no_exponen_token(
    status_code: int,
    headers: dict[str, str],
    body: dict[str, str],
    texto_esperado: str,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, headers=headers, json=body)

    with ClienteGitHub(
        token=SecretStr(TOKEN_SECRETO), transport=httpx.MockTransport(handler)
    ) as gh:
        with pytest.raises(GitHubError) as exc_info:
            gh.ultimo_commit("org/docs", "main")

    mensaje = str(exc_info.value)
    assert texto_esperado in mensaje
    assert TOKEN_SECRETO not in mensaje
    assert "Authorization" not in mensaje
    assert "Bearer" not in mensaje


def test_cliente_github_403_rate_limit_sin_token_sugiere_github_token() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0"},
            json={"message": "API rate limit exceeded"},
        )

    with ClienteGitHub(token=None, transport=httpx.MockTransport(handler)) as gh:
        with pytest.raises(GitHubError, match="GITHUB_TOKEN"):
            gh.ultimo_commit("org/docs", "main")


def test_cliente_github_timeout_y_error_red_no_exponen_token() -> None:
    def handler_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    def handler_red(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sin conexión", request=request)

    with ClienteGitHub(
        token=SecretStr(TOKEN_SECRETO), transport=httpx.MockTransport(handler_timeout)
    ) as gh:
        with pytest.raises(GitHubError, match="Timeout") as exc_timeout:
            gh.ultimo_commit("org/docs", "main")
    assert TOKEN_SECRETO not in str(exc_timeout.value)

    with ClienteGitHub(
        token=SecretStr(TOKEN_SECRETO), transport=httpx.MockTransport(handler_red)
    ) as gh:
        with pytest.raises(GitHubError, match="Error de red") as exc_red:
            gh.ultimo_commit("org/docs", "main")
    assert TOKEN_SECRETO not in str(exc_red.value)


# --- Filtro de alcance y normalización de carpeta ----------------------------------------


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("/", None),
        ("///", None),
        ("docs", "docs"),
        ("  /docs/  ", "docs"),
        ("/docs/sub/", "docs/sub"),
    ],
)
def test_normalizar_carpeta(entrada: str | None, esperado: str | None) -> None:
    assert normalizar_carpeta(entrada) == esperado


@pytest.mark.parametrize(
    ("path", "carpeta", "esperado"),
    [
        ("README.md", None, True),
        ("README.MD", None, True),
        ("docs/Guia.Md", None, True),
        ("docs/manual.pdf", None, True),
        ("docs/MANUAL.PDF", None, True),
        ("docs/Manual.Pdf", None, True),
        ("docs/notas.txt", None, False),
        ("docs/README", None, False),
        ("docs/.md", None, False),
        (".md", None, False),
        ("docs/.pdf", None, False),
        (".pdf", None, False),
        ("docs/a.md", "docs", True),
        ("docs/sub/b.MD", "/docs/", True),
        ("docs/manual.pdf", "docs", True),
        ("docs/sub/MANUAL.PDF", "/docs/", True),
        ("docs2/a.md", "docs", False),
        ("docs2/manual.pdf", "docs", False),
        ("docs.md", "docs", False),
        ("docs.pdf", "docs", False),
        ("README.md", "docs", False),
        ("manual.pdf", "docs", False),
        ("docs/a.txt", "docs", False),
        ("README.md", "  /  ", True),
    ],
)
def test_esta_en_alcance(path: str, carpeta: str | None, esperado: bool) -> None:
    assert esta_en_alcance(path, carpeta) is esperado


# --- Decisión de modo en sincronizar_repo ------------------------------------------------


def test_modo_sin_docs_usa_completo(monkeypatch: pytest.MonkeyPatch) -> None:
    db, conn_lock = _db_con_commits([])
    gh = MagicMock(spec=ClienteGitHub)
    gh.ultimo_commit.return_value = SHA_1
    gh.arbol.return_value = ["docs/a.md", "docs/ignorar.txt"]
    gh.contenido.return_value = b"# Contenido\n"

    ingest_mock = MagicMock(
        return_value=ResultadoIngestaRepo(
            document_id=uuid4(), chunks_count=1, accion="creado"
        )
    )
    monkeypatch.setattr("app.services.github_sync.ingest_repo_document", ingest_mock)

    resumen = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert resumen.modo == "completo"
    assert resumen.nuevos == 1
    assert resumen.errores == []
    gh.comparar.assert_not_called()
    gh.arbol.assert_called_once_with("org/docs", SHA_1)
    gh.contenido.assert_called_once_with("org/docs", "docs/a.md", SHA_1)
    conn_lock.close.assert_called_once()


def test_modo_mismo_commit_devuelve_sin_cambios_sin_bajar_nada() -> None:
    db, conn_lock = _db_con_commits([SHA_1])
    gh = MagicMock(spec=ClienteGitHub)
    gh.ultimo_commit.return_value = SHA_1

    resumen = sincronizar_repo(db, "omint", "org/docs", "main", github=gh)

    assert resumen == ResumenSync(
        repo="org/docs",
        rama="main",
        commit_sha=SHA_1,
        modo="sin_cambios",
        nuevos=0,
        actualizados=0,
        sin_cambios=0,
        borrados=0,
        errores=[],
    )
    gh.comparar.assert_not_called()
    gh.arbol.assert_not_called()
    gh.contenido.assert_not_called()
    db.rollback.assert_called_once()
    conn_lock.close.assert_called_once()


def test_modo_un_commit_distinto_usa_compare(monkeypatch: pytest.MonkeyPatch) -> None:
    db, _ = _db_con_commits([SHA_1])
    gh = MagicMock(spec=ClienteGitHub)
    gh.ultimo_commit.return_value = SHA_2
    gh.comparar.return_value = ResultadoCompare(
        status="ahead",
        archivos=[
            ArchivoCompare(filename="docs/nuevo.md", status="added"),
            ArchivoCompare(filename="docs/readme.txt", status="added"),
        ],
    )
    gh.contenido.return_value = b"# Nuevo\n"

    ingest_mock = MagicMock(
        return_value=ResultadoIngestaRepo(
            document_id=uuid4(), chunks_count=1, accion="creado"
        )
    )
    monkeypatch.setattr("app.services.github_sync.ingest_repo_document", ingest_mock)

    resumen = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert resumen.modo == "compare"
    assert resumen.nuevos == 1
    gh.comparar.assert_called_once_with("org/docs", SHA_1, SHA_2)
    gh.arbol.assert_not_called()
    gh.contenido.assert_called_once_with("org/docs", "docs/nuevo.md", SHA_2)


def test_modo_varios_commits_cae_a_completo() -> None:
    db, _ = _db_con_commits([SHA_1, SHA_2])
    gh = MagicMock(spec=ClienteGitHub)
    gh.ultimo_commit.return_value = SHA_2
    gh.arbol.return_value = []

    resumen = sincronizar_repo(db, "omint", "org/docs", "main", github=gh)

    assert resumen.modo == "completo"
    gh.comparar.assert_not_called()
    gh.arbol.assert_called_once_with("org/docs", SHA_2)


def test_compare_404_cae_a_completo() -> None:
    db, _ = _db_con_commits([SHA_1])
    gh = MagicMock(spec=ClienteGitHub)
    gh.ultimo_commit.return_value = SHA_2
    gh.comparar.side_effect = CompareNoDisponibleError("404")
    gh.arbol.return_value = []

    resumen = sincronizar_repo(db, "omint", "org/docs", "main", github=gh)

    assert resumen.modo == "completo"
    gh.comparar.assert_called_once_with("org/docs", SHA_1, SHA_2)
    gh.arbol.assert_called_once_with("org/docs", SHA_2)


@pytest.mark.parametrize("status_no_ahead", ["diverged", "behind", "identical"])
def test_compare_status_distinto_de_ahead_cae_a_completo(status_no_ahead: str) -> None:
    db, _ = _db_con_commits([SHA_1])
    gh = MagicMock(spec=ClienteGitHub)
    gh.ultimo_commit.return_value = SHA_2
    gh.comparar.return_value = ResultadoCompare(status=status_no_ahead, archivos=[])
    gh.arbol.return_value = []

    resumen = sincronizar_repo(db, "omint", "org/docs", "main", github=gh)

    assert resumen.modo == "completo"
    gh.arbol.assert_called_once_with("org/docs", SHA_2)


def test_compare_con_300_archivos_cae_a_completo() -> None:
    db, _ = _db_con_commits([SHA_1])
    gh = MagicMock(spec=ClienteGitHub)
    gh.ultimo_commit.return_value = SHA_2
    gh.comparar.return_value = ResultadoCompare(
        status="ahead",
        archivos=[
            ArchivoCompare(filename=f"docs/f{i}.md", status="modified")
            for i in range(300)
        ],
    )
    gh.arbol.return_value = []

    resumen = sincronizar_repo(db, "omint", "org/docs", "main", github=gh)

    assert resumen.modo == "completo"
    gh.arbol.assert_called_once_with("org/docs", SHA_2)


def test_archivo_mayor_a_max_upload_mb_se_anota_en_errores_sin_ingestar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, _ = _db_con_commits([])
    gh = MagicMock(spec=ClienteGitHub)
    gh.ultimo_commit.return_value = SHA_1
    gh.arbol.return_value = ["docs/gigante.md"]
    gh.contenido.return_value = b"x" * (1024 * 1024 + 1)

    monkeypatch.setattr(settings, "max_upload_mb", 1)
    ingest_mock = MagicMock()
    monkeypatch.setattr("app.services.github_sync.ingest_repo_document", ingest_mock)

    resumen = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert resumen.nuevos == 0
    assert len(resumen.errores) == 1
    assert resumen.errores[0].path == "docs/gigante.md"
    assert "tamaño máximo" in resumen.errores[0].motivo
    ingest_mock.assert_not_called()
    stmt_update = db.execute.call_args.args[0]
    assert stmt_update.compile().params["commit_sha"] is None
    db.commit.assert_called_once()


def test_lock_ocupado_lanza_sync_en_curso_sin_llamar_a_github() -> None:
    db, conn_lock = _db_con_commits([], lock_ok=False)
    gh = MagicMock(spec=ClienteGitHub)

    with pytest.raises(SyncEnCursoError):
        sincronizar_repo(db, "omint", "org/docs", "main", github=gh)

    gh.ultimo_commit.assert_not_called()
    conn_lock.close.assert_called_once()


def test_cli_cliente_inexistente_o_inactivo_devuelve_1(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db = MagicMock()
    db.get.return_value = None
    monkeypatch.setattr("app.services.github_sync.SessionLocal", lambda: db)

    codigo = main(["no-existe", "org/docs", "main"])

    assert codigo == 1
    assert "no existe o está inactivo" in capsys.readouterr().err
    db.close.assert_called_once()


def test_cli_exito_imprime_resumen_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = MagicMock()
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    monkeypatch.setattr("app.services.github_sync.SessionLocal", lambda: db)
    monkeypatch.setattr(
        "app.services.github_sync.sincronizar_repo",
        lambda **_kwargs: ResumenSync(
            repo="org/docs",
            rama="main",
            commit_sha=SHA_1,
            modo="completo",
            nuevos=2,
            actualizados=0,
            sin_cambios=0,
            borrados=0,
            errores=[ErrorArchivo(path="docs/vacio.md", motivo="sin texto")],
        ),
    )

    with caplog.at_level(logging.INFO):
        codigo = main(["omint", "org/docs", "main", "docs"])

    assert codigo == 0
    salida = json.loads(capsys.readouterr().out)
    assert salida["repo"] == "org/docs"
    assert salida["modo"] == "completo"
    assert salida["nuevos"] == 2
    assert salida["errores"] == [{"path": "docs/vacio.md", "motivo": "sin texto"}]
    db.close.assert_called_once()


# --- Sync completo y compare con .md y .pdf (sin red ni Postgres) ------------------------


SHA_3 = "3" * 40
SHA_4 = "4" * 40

MD_GUIA = (
    "# Guía de soporte\n\n"
    "Introducción general.\n\n"
    "## Reinicio\n\n"
    "Mantener presionado el botón diez segundos.\n"
).encode("utf-8")


def _escapar_pdf_texto(texto: str) -> str:
    return texto.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _construir_pdf_multipagina(paginas: Sequence[Sequence[str]]) -> bytes:
    """Construye un PDF mínimo válido de N páginas con líneas reales de texto."""
    objetos: list[bytes] = []
    num_paginas = len(paginas)
    ids_paginas = [4 + i * 2 for i in range(num_paginas)]
    kids = " ".join(f"{pid} 0 R" for pid in ids_paginas)

    objetos.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objetos.append(f"<< /Type /Pages /Kids [{kids}] /Count {num_paginas} >>".encode("ascii"))
    objetos.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    for idx, lineas in enumerate(paginas):
        page_id = 4 + idx * 2
        content_id = page_id + 1
        objetos.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {content_id} 0 R /Resources << /Font << /F1 3 0 R >> >> >>".encode("ascii")
        )
        if lineas:
            comandos = ["BT /F1 12 Tf 50 750 Td 18 TL"]
            for linea in lineas:
                comandos.append(f"({_escapar_pdf_texto(linea)}) '")
            comandos.append("ET")
            stream = " ".join(comandos).encode("latin-1")
        else:
            stream = b""
        objetos.append(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream"
        )

    salida = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj_id, cuerpo in enumerate(objetos, start=1):
        offsets.append(len(salida))
        salida.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        salida.extend(cuerpo)
        salida.extend(b"\nendobj\n")

    xref_pos = len(salida)
    salida.extend(f"xref\n0 {len(objetos) + 1}\n".encode("ascii"))
    salida.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        salida.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    salida.extend(
        f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(salida)


PDF_V1 = _construir_pdf_multipagina(
    [
        ["Manual PDF pagina uno."],
        ["Manual PDF pagina dos."],
    ]
)

PDF_V2 = _construir_pdf_multipagina(
    [
        ["Manual PDF actualizado pagina uno."],
        ["Manual PDF actualizado pagina dos."],
        ["Manual PDF actualizado pagina tres."],
    ]
)

PDF_SIN_TEXTO = _construir_pdf_multipagina([[]])


class _GitHubSimulado:
    """Servidor GitHub simulado en memoria sobre `httpx.MockTransport`."""

    def __init__(
        self,
        *,
        commits: dict[str, dict[str, bytes]],
        head: str,
        compare_status: str = "ahead",
        compare_files: list[dict[str, str]] | None = None,
    ) -> None:
        self.commits = commits
        self.head = head
        self.compare_status = compare_status
        self.compare_files = compare_files
        self.pedidos: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        ruta = request.url.path
        self.pedidos.append(f"{request.method} {ruta}")

        if "/branches/" in ruta:
            return httpx.Response(200, json={"commit": {"sha": self.head}})

        if "/git/trees/" in ruta:
            sha = ruta.rsplit("/", 1)[-1]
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
            path = unquote(ruta.split("/contents/", 1)[1])
            archivos = self.commits.get(sha, {})
            if path not in archivos:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, content=archivos[path])

        return httpx.Response(404, json={"message": "Unknown route"})

    def cliente(self) -> ClienteGitHub:
        return ClienteGitHub(transport=httpx.MockTransport(self.handler))


class _ResultadoScalars:
    def __init__(self, valores: list[object]) -> None:
        self._valores = valores

    def all(self) -> list[object]:
        return list(self._valores)


class _RepoDBMemoria:
    """Sesión falsa en memoria que persiste `Document` y `Chunk` para ejercitar `sincronizar_repo`."""

    def __init__(self) -> None:
        self.docs: dict[UUID, Document] = {}
        self.chunks_por_doc: dict[UUID, list[Chunk]] = {}
        self._conn_lock = MagicMock()
        self._conn_lock.execute.return_value.scalar.return_value = True
        self._bind = MagicMock()
        self._bind.connect.return_value = self._conn_lock

    def get_bind(self) -> MagicMock:
        return self._bind

    def _docs_filtrados(self, params: dict[str, object]) -> list[Document]:
        client_id = params.get("client_id_1")
        source = params.get("source_1")
        repo = params.get("repo_1")
        return [
            doc
            for doc in self.docs.values()
            if (client_id is None or doc.client_id == client_id)
            and (source is None or doc.source == source)
            and (repo is None or doc.repo == repo)
        ]

    def scalars(self, stmt) -> _ResultadoScalars:
        compiled = stmt.compile()
        sql = str(compiled)
        params = compiled.params
        docs = self._docs_filtrados(params)

        if "SELECT DISTINCT documents.commit_sha" in sql:
            vistos: list[str | None] = []
            for doc in docs:
                if doc.commit_sha not in vistos:
                    vistos.append(doc.commit_sha)
            return _ResultadoScalars(vistos)

        if "SELECT documents.id" in sql:
            if "NOT IN" in sql:
                actuales = set(params["path_1"])
                return _ResultadoScalars(
                    [doc.id for doc in docs if doc.path is None or doc.path not in actuales]
                )
            if "documents.path =" in sql:
                path = params["path_1"]
                return _ResultadoScalars([doc.id for doc in docs if doc.path == path])
            return _ResultadoScalars([doc.id for doc in docs])

        raise AssertionError(f"Consulta scalars inesperada: {sql}")

    def scalar(self, stmt):
        compiled = stmt.compile()
        sql = str(compiled)
        params = compiled.params

        if "count(chunks.id)" in sql:
            return len(self.chunks_por_doc.get(params["document_id_1"], []))

        if "FROM documents" in sql and "documents.path =" in sql:
            path = params["path_1"]
            for doc in self._docs_filtrados(params):
                if doc.path == path:
                    return doc
            return None

        raise AssertionError(f"Consulta scalar inesperada: {sql}")

    def add(self, obj: object) -> None:
        if isinstance(obj, Document):
            if obj.id is None:
                obj.id = uuid4()
            self.docs[obj.id] = obj

    def add_all(self, objs: Sequence[object]) -> None:
        for obj in objs:
            if isinstance(obj, Chunk):
                self.chunks_por_doc.setdefault(obj.document_id, []).append(obj)

    def execute(self, stmt) -> None:
        compiled = stmt.compile()
        params = compiled.params

        if isinstance(stmt, Delete) and stmt.table.name == "chunks":
            valor = params["document_id_1"]
            ids = valor if isinstance(valor, (list, tuple, set)) else [valor]
            for doc_id in ids:
                self.chunks_por_doc.pop(doc_id, None)
            return

        if isinstance(stmt, Delete) and stmt.table.name == "documents":
            ids = set(params["id_1"])
            for doc in list(self._docs_filtrados(params)):
                if doc.id in ids:
                    self.docs.pop(doc.id, None)
            return

        if isinstance(stmt, Update) and stmt.table.name == "documents":
            nuevo_sha = params["commit_sha"]
            for doc in self._docs_filtrados(params):
                doc.commit_sha = nuevo_sha
            return

        raise AssertionError(f"Sentencia execute inesperada: {compiled}")

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def docs_por_path(self) -> dict[str, Document]:
        return {doc.path: doc for doc in self.docs.values() if doc.path is not None}


def test_sync_md_y_pdf_creado_y_segunda_ronda_sin_cambios() -> None:
    db = _RepoDBMemoria()
    fake = _GitHubSimulado(
        head=SHA_1,
        commits={
            SHA_1: {
                "docs/guia.md": MD_GUIA,
                "docs/manual.pdf": PDF_V1,
                "docs/ignorar.txt": b"no entra",
                "fuera.pdf": PDF_V1,
            },
            SHA_2: {
                "docs/guia.md": MD_GUIA,
                "docs/manual.pdf": PDF_V1,
            },
        },
    )

    with fake.cliente() as gh:
        primero = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert primero.modo == "completo"
    assert primero.nuevos == 2
    assert primero.actualizados == 0
    assert primero.sin_cambios == 0
    assert primero.borrados == 0
    assert primero.errores == []

    docs = db.docs_por_path()
    assert set(docs.keys()) == {"docs/guia.md", "docs/manual.pdf"}
    assert all(doc.commit_sha == SHA_1 for doc in docs.values())
    chunks_pdf = db.chunks_por_doc[docs["docs/manual.pdf"].id]
    assert [c.page_number for c in chunks_pdf] == [1, 2]

    # Mismo commit -> corta rápido en sin_cambios sin bajar archivos.
    fake.pedidos.clear()
    with fake.cliente() as gh:
        mismo_commit = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert mismo_commit.modo == "sin_cambios"
    assert mismo_commit.errores == []
    assert not any("/contents/" in p for p in fake.pedidos)

    # Nuevo commit con los mismos archivos (fallback completo): ambos reportan sin_cambios.
    fake.head = SHA_2
    fake.compare_files = None
    with fake.cliente() as gh:
        segunda_ronda = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert segunda_ronda.modo == "completo"
    assert segunda_ronda.nuevos == 0
    assert segunda_ronda.actualizados == 0
    assert segunda_ronda.sin_cambios == 2
    assert segunda_ronda.borrados == 0
    assert segunda_ronda.errores == []
    assert all(doc.commit_sha == SHA_2 for doc in db.docs_por_path().values())


def test_sync_pdf_modificado_actualiza_y_pdf_eliminado_se_borra() -> None:
    db = _RepoDBMemoria()
    fake = _GitHubSimulado(
        head=SHA_1,
        commits={
            SHA_1: {"docs/guia.md": MD_GUIA, "docs/manual.pdf": PDF_V1},
            SHA_2: {"docs/guia.md": MD_GUIA, "docs/manual.pdf": PDF_V2},
            SHA_3: {"docs/guia.md": MD_GUIA},
        },
    )

    with fake.cliente() as gh:
        sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    id_pdf = db.docs_por_path()["docs/manual.pdf"].id

    # Modificación del PDF en compare -> actualizado manteniendo document_id y nuevas páginas.
    fake.head = SHA_2
    fake.compare_status = "ahead"
    fake.compare_files = [{"filename": "docs/manual.pdf", "status": "modified"}]
    with fake.cliente() as gh:
        modificado = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert modificado.modo == "compare"
    assert modificado.actualizados == 1
    assert modificado.nuevos == 0
    assert modificado.borrados == 0
    assert modificado.errores == []
    doc_pdf = db.docs_por_path()["docs/manual.pdf"]
    assert doc_pdf.id == id_pdf
    assert doc_pdf.commit_sha == SHA_2
    assert [c.page_number for c in db.chunks_por_doc[id_pdf]] == [1, 2, 3]

    # Eliminación del PDF en compare -> borrado de la base y sus fragmentos.
    fake.head = SHA_3
    fake.compare_files = [{"filename": "docs/manual.pdf", "status": "removed"}]
    with fake.cliente() as gh:
        eliminado = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert eliminado.modo == "compare"
    assert eliminado.borrados == 1
    assert eliminado.errores == []
    assert set(db.docs_por_path().keys()) == {"docs/guia.md"}
    assert id_pdf not in db.chunks_por_doc


def test_sync_pdf_eliminado_en_modo_completo_se_borra() -> None:
    db = _RepoDBMemoria()
    fake = _GitHubSimulado(
        head=SHA_1,
        commits={
            SHA_1: {"docs/guia.md": MD_GUIA, "docs/manual.pdf": PDF_V1},
            SHA_2: {"docs/guia.md": MD_GUIA},
        },
    )

    with fake.cliente() as gh:
        sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    id_pdf = db.docs_por_path()["docs/manual.pdf"].id

    fake.head = SHA_2
    fake.compare_files = None
    with fake.cliente() as gh:
        resumen = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert resumen.modo == "completo"
    assert resumen.sin_cambios == 1
    assert resumen.borrados == 1
    assert resumen.errores == []
    assert set(db.docs_por_path().keys()) == {"docs/guia.md"}
    assert id_pdf not in db.chunks_por_doc


def test_sync_pdf_sin_texto_danado_y_grande_registran_error_sin_frenar_md(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    db = _RepoDBMemoria()
    pdf_grande = b"%PDF-1.4\n" + (b"0" * (1024 * 1024))
    fake = _GitHubSimulado(
        head=SHA_1,
        commits={
            SHA_1: {
                "docs/guia.md": MD_GUIA,
                "docs/escaneado.pdf": PDF_SIN_TEXTO,
                "docs/danado.pdf": b"esto no empieza con cabecera pdf",
                "docs/corrupto.pdf": b"%PDF-1.4 basura corrupta sin xref",
                "docs/grande.pdf": pdf_grande,
            }
        },
    )

    with fake.cliente() as gh:
        resumen = sincronizar_repo(db, "omint", "org/docs", "main", "docs", github=gh)

    assert resumen.modo == "completo"
    assert resumen.nuevos == 1
    assert resumen.actualizados == 0
    assert resumen.borrados == 0

    errores_por_path = {e.path: e.motivo for e in resumen.errores}
    assert set(errores_por_path.keys()) == {
        "docs/escaneado.pdf",
        "docs/danado.pdf",
        "docs/corrupto.pdf",
        "docs/grande.pdf",
    }
    assert "texto" in errores_por_path["docs/escaneado.pdf"].lower()
    assert "pdf válido" in errores_por_path["docs/danado.pdf"].lower()
    assert "corrupto" in errores_por_path["docs/corrupto.pdf"].lower()
    assert "tamaño máximo" in errores_por_path["docs/grande.pdf"].lower()

    docs = db.docs_por_path()
    assert set(docs.keys()) == {"docs/guia.md"}
    # Al haber errores en archivos del repo, commit_sha queda en None para reintentar.
    assert docs["docs/guia.md"].commit_sha is None
