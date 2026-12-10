"""Tests unitarios (sin base ni red) para el cliente y servicio de sync de GitHub (M2-17)."""

import json
import logging
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
from pydantic import SecretStr
import pytest

from app.config import settings
from app.models import Cliente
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
        ("docs/manual.pdf", None, False),
        ("docs/notas.txt", None, False),
        ("docs/README", None, False),
        ("docs/.md", None, False),
        (".md", None, False),
        ("docs/a.md", "docs", True),
        ("docs/sub/b.MD", "/docs/", True),
        ("docs2/a.md", "docs", False),
        ("docs.md", "docs", False),
        ("README.md", "docs", False),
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
