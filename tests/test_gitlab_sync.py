"""Tests unitarios (sin base ni red) para ClienteGitLab, registro de proveedores y sync GitLab."""

import json
import logging
from unittest.mock import MagicMock
from urllib.parse import unquote

import httpx
from pydantic import SecretStr
import pytest

from app.config import PROVEEDORES_GIT_SOPORTADOS, settings
from app.models import Cliente
from app.services.github_sync import (
    PROVEEDORES_GIT,
    ArchivoCompare,
    ClienteGitHub,
    ClienteGitLab,
    CompareNoDisponibleError,
    GitLabError,
    ProveedorGit,
    ProveedorGitError,
    ResultadoCompare,
    ResumenSync,
    crear_cliente_git,
    main,
    sincronizar_repo,
)
from tests.test_github_sync import (
    MD_GUIA,
    PDF_V1,
    PDF_V2,
    SHA_1,
    SHA_2,
    SHA_3,
    _GitHubSimulado,
    _RepoDBMemoria,
)

TOKEN_GITLAB_SECRETO = "glpat-super_secreto_no_filtrar_9876543210"

MD_FAQ = "# Preguntas frecuentes\n\nRespuestas rápidas para soporte.\n".encode("utf-8")
MD_NUEVO = "# Novedades\n\nDocumento agregado en el segundo commit.\n".encode("utf-8")
MD_RENOMBRADO = "# Procedimiento\n\nContenido del archivo renombrado.\n".encode("utf-8")


# --- Protocolo, registro y fábrica de clientes -------------------------------------------


def test_clientes_cumplen_protocolo_proveedor_git() -> None:
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json={}))
    with (
        ClienteGitHub(transport=transport) as gh,
        ClienteGitLab(transport=transport) as gl,
    ):
        assert isinstance(gh, ProveedorGit)
        assert isinstance(gl, ProveedorGit)


def test_registro_proveedores_coincide_con_config() -> None:
    assert PROVEEDORES_GIT == {"github": ClienteGitHub, "gitlab": ClienteGitLab}
    assert set(PROVEEDORES_GIT.keys()) == PROVEEDORES_GIT_SOPORTADOS


def test_crear_cliente_git_usa_settings_y_url_opcional(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "github_token", SecretStr("ghp_test_token"))
    monkeypatch.setattr(settings, "github_api_url", "https://api.github.ejemplo.com")
    monkeypatch.setattr(settings, "github_timeout_segundos", 22.0)
    monkeypatch.setattr(settings, "gitlab_token", SecretStr(TOKEN_GITLAB_SECRETO))
    monkeypatch.setattr(settings, "gitlab_api_url", "https://gitlab.ejemplo.com/api/v4")
    monkeypatch.setattr(settings, "gitlab_timeout_segundos", 30.0)

    with crear_cliente_git("github") as gh:
        assert isinstance(gh, ClienteGitHub)
        assert gh._api_url == "https://api.github.ejemplo.com"
        assert gh._timeout_segundos == 22.0
        assert gh._token is not None
        assert gh._token.get_secret_value() == "ghp_test_token"

    with crear_cliente_git("gitlab") as gl:
        assert isinstance(gl, ClienteGitLab)
        assert gl._api_url == "https://gitlab.ejemplo.com/api/v4"
        assert gl._timeout_segundos == 30.0
        assert gl._token is not None
        assert gl._token.get_secret_value() == TOKEN_GITLAB_SECRETO

    with crear_cliente_git(
        "gitlab", url="https://gitlab.miempresa.com/api/v4/"
    ) as gl_custom:
        assert isinstance(gl_custom, ClienteGitLab)
        assert gl_custom._api_url == "https://gitlab.miempresa.com/api/v4"


def test_crear_cliente_git_rechaza_proveedor_desconocido_y_url_no_https() -> None:
    with pytest.raises(ProveedorGitError, match="bitbucket"):
        crear_cliente_git("bitbucket")

    with pytest.raises(ValueError, match="https://"):
        crear_cliente_git("gitlab", url="http://gitlab.local/api/v4")


def test_agregar_proveedor_en_registro_funciona_sin_tocar_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Registrar una clase nueva en PROVEEDORES_GIT alcanza para crearla y sincronizar."""

    class ClienteFalsoExtra:
        nombre_visible = "ExtraGit"
        _setting_token = "extra_token"
        _setting_api_url = "extra_api_url"
        _setting_timeout = "extra_timeout"

        def __init__(self, *, token=None, api_url=None, timeout_segundos=None) -> None:
            self.api_url = api_url
            self.cerrado = False

        def __enter__(self) -> "ClienteFalsoExtra":
            return self

        def __exit__(self, *_exc: object) -> None:
            self.close()

        def close(self) -> None:
            self.cerrado = True

        def ultimo_commit(self, repo: str, rama: str) -> str:
            return SHA_1

        def arbol(self, repo: str, sha: str) -> list[str]:
            return ["docs/guia.md"]

        def comparar(self, repo: str, base: str, head: str) -> ResultadoCompare:
            return ResultadoCompare(status="ahead", archivos=[])

        def contenido(self, repo: str, path: str, sha: str) -> bytes:
            return MD_GUIA

    monkeypatch.setitem(PROVEEDORES_GIT, "extragit", ClienteFalsoExtra)
    db = _RepoDBMemoria()

    resumen = sincronizar_repo(
        db,
        "omint",
        "org/docs",
        "main",
        "docs",
        proveedor="extragit",
        url="https://extragit.ejemplo.com/api",
    )

    assert resumen.modo == "completo"
    assert resumen.nuevos == 1
    doc = db.docs_por_path()["docs/guia.md"]
    assert doc.source == "extragit"


# --- ClienteGitLab: headers, encoding, paginación, compare y errores ---------------------


def test_cliente_gitlab_ultimo_commit_sin_token_y_con_subgrupo() -> None:
    capturados: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        capturados.append(request)
        return httpx.Response(200, json={"name": "feature/guia #1", "commit": {"id": SHA_1}})

    with ClienteGitLab(token=None, transport=httpx.MockTransport(handler)) as gl:
        sha = gl.ultimo_commit("grupo/subgrupo/manuales", "feature/guia #1")

    assert sha == SHA_1
    assert len(capturados) == 1
    req = capturados[0]
    assert "private-token" not in req.headers
    assert (
        req.url.raw_path.decode("ascii")
        == "/api/v4/projects/grupo%2Fsubgrupo%2Fmanuales/repository/branches/feature%2Fguia%20%231"
    )


@pytest.mark.parametrize("token_vacio", ["", "   ", SecretStr(""), SecretStr("  ")])
def test_cliente_gitlab_token_vacio_no_envia_private_token(
    token_vacio: str | SecretStr,
) -> None:
    capturados: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        capturados.append(request)
        return httpx.Response(200, json={"commit": {"id": SHA_1}})

    with ClienteGitLab(token=token_vacio, transport=httpx.MockTransport(handler)) as gl:
        gl.ultimo_commit("grupo/docs", "main")

    assert "private-token" not in capturados[0].headers


def test_cliente_gitlab_headers_con_token_y_url_propia() -> None:
    capturados: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        capturados.append(request)
        return httpx.Response(200, json={"commit": {"id": SHA_1}})

    with ClienteGitLab(
        token=SecretStr(TOKEN_GITLAB_SECRETO),
        api_url="https://gitlab.miempresa.com/api/v4/",
        transport=httpx.MockTransport(handler),
    ) as gl:
        sha = gl.ultimo_commit("grupo/subgrupo/docs", "main")

    assert sha == SHA_1
    req = capturados[0]
    assert req.headers["private-token"] == TOKEN_GITLAB_SECRETO
    assert str(req.url) == (
        "https://gitlab.miempresa.com/api/v4/projects/"
        "grupo%2Fsubgrupo%2Fdocs/repository/branches/main"
    )


def test_cliente_gitlab_arbol_recorre_dos_paginas_con_x_next_page() -> None:
    pedidos: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        pedidos.append(request)
        pagina = request.url.params.get("page", "1")
        assert request.url.params.get("ref") == SHA_1
        assert request.url.params.get("recursive") == "true"
        assert request.url.params.get("per_page") == "100"

        if pagina == "1":
            return httpx.Response(
                200,
                headers={"X-Next-Page": "2"},
                json=[
                    {"path": "docs", "type": "tree"},
                    {"path": "docs/guia.md", "type": "blob"},
                    {"path": "submodulo", "type": "commit"},
                ],
            )
        return httpx.Response(
            200,
            headers={"X-Next-Page": ""},
            json=[
                {"path": "docs/sub", "type": "tree"},
                {"path": "docs/sub/manual.pdf", "type": "blob"},
                {"path": "README.md", "type": "blob"},
            ],
        )

    with ClienteGitLab(transport=httpx.MockTransport(handler)) as gl:
        paths = gl.arbol("grupo/subgrupo/docs", SHA_1)

    assert paths == ["docs/guia.md", "docs/sub/manual.pdf", "README.md"]
    assert len(pedidos) == 2
    assert (
        pedidos[0].url.raw_path.decode("ascii").split("?", 1)[0]
        == "/api/v4/projects/grupo%2Fsubgrupo%2Fdocs/repository/tree"
    )
    assert "page" not in pedidos[0].url.params
    assert pedidos[1].url.params.get("page") == "2"


def test_cliente_gitlab_arbol_protege_contra_x_next_page_repetido() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"X-Next-Page": "1"},
            json=[{"path": "docs/a.md", "type": "blob"}],
        )

    with ClienteGitLab(transport=httpx.MockTransport(handler)) as gl:
        with pytest.raises(GitLabError, match="X-Next-Page"):
            gl.arbol("grupo/docs", SHA_1)


def test_cliente_gitlab_comparar_mapea_agregado_modificado_borrado_y_renombrado() -> None:
    capturados: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        capturados.append(request)
        return httpx.Response(
            200,
            json={
                "compare_timeout": False,
                "compare_same_ref": False,
                "diffs": [
                    {
                        "old_path": "docs/nuevo.md",
                        "new_path": "docs/nuevo.md",
                        "new_file": True,
                        "renamed_file": False,
                        "deleted_file": False,
                    },
                    {
                        "old_path": "docs/guia.md",
                        "new_path": "docs/guia.md",
                        "new_file": False,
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
                        "old_path": "docs/antes.md",
                        "new_path": "docs/despues.md",
                        "new_file": False,
                        "renamed_file": True,
                        "deleted_file": False,
                    },
                ],
            },
        )

    with ClienteGitLab(transport=httpx.MockTransport(handler)) as gl:
        resultado = gl.comparar("grupo/subgrupo/docs", SHA_1, SHA_2)

    assert len(capturados) == 1
    req = capturados[0]
    assert (
        req.url.raw_path.decode("ascii")
        == f"/api/v4/projects/grupo%2Fsubgrupo%2Fdocs/repository/compare?from={SHA_1}&to={SHA_2}"
    )
    assert resultado == ResultadoCompare(
        status="ahead",
        archivos=[
            ArchivoCompare(filename="docs/nuevo.md", status="added"),
            ArchivoCompare(filename="docs/guia.md", status="modified"),
            ArchivoCompare(filename="docs/viejo.md", status="removed"),
            ArchivoCompare(
                filename="docs/despues.md",
                status="renamed",
                previous_filename="docs/antes.md",
            ),
        ],
    )


@pytest.mark.parametrize(
    ("status_code", "respuesta_kwargs"),
    [
        (200, {"json": {"compare_timeout": True, "diffs": []}}),
        (200, {"json": {"compare_overflow": True, "diffs": []}}),
        (200, {"json": {"diffs": "invalido"}}),
        (200, {"json": {"diffs": [{"renamed_file": True, "new_path": "docs/a.md"}]}}),
        (200, {"content": b"no-es-json"}),
        (404, {"json": {"message": "404 Ref Not Found"}}),
        (400, {"json": {"message": "400 Bad request"}}),
    ],
)
def test_cliente_gitlab_comparar_casos_no_disponibles_lanzan_compare_no_disponible(
    status_code: int, respuesta_kwargs: dict[str, object]
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, **respuesta_kwargs)

    with ClienteGitLab(transport=httpx.MockTransport(handler)) as gl:
        with pytest.raises(CompareNoDisponibleError):
            gl.comparar("grupo/docs", SHA_1, SHA_2)


def test_cliente_gitlab_contenido_codifica_subcarpetas_espacios_y_subgrupo() -> None:
    rutas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        rutas.append(request.url.raw_path.decode("ascii"))
        return httpx.Response(200, content=PDF_V1)

    with ClienteGitLab(transport=httpx.MockTransport(handler)) as gl:
        contenido = gl.contenido(
            "grupo/subgrupo/manuales",
            "docs/guía rápida/manual #1.pdf",
            SHA_1,
        )

    assert contenido == PDF_V1
    assert rutas == [
        "/api/v4/projects/grupo%2Fsubgrupo%2Fmanuales/repository/files/"
        f"docs%2Fgu%C3%ADa%20r%C3%A1pida%2Fmanual%20%231.pdf/raw?ref={SHA_1}"
    ]


@pytest.mark.parametrize(
    ("status_code", "token", "textos_esperados"),
    [
        (401, None, ["401", "GITLAB_TOKEN"]),
        (401, SecretStr(TOKEN_GITLAB_SECRETO), ["401", "GITLAB_TOKEN"]),
        (403, SecretStr(TOKEN_GITLAB_SECRETO), ["403", "GITLAB_TOKEN"]),
        (404, None, ["404", "GITLAB_TOKEN"]),
        (404, SecretStr(TOKEN_GITLAB_SECRETO), ["404", "GITLAB_TOKEN"]),
        (429, SecretStr(TOKEN_GITLAB_SECRETO), ["429", "límite de pedidos"]),
        (500, SecretStr(TOKEN_GITLAB_SECRETO), ["500"]),
        (503, SecretStr(TOKEN_GITLAB_SECRETO), ["503"]),
    ],
)
def test_cliente_gitlab_errores_http_en_espanol_y_sin_exponer_token(
    status_code: int,
    token: SecretStr | None,
    textos_esperados: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"message": "error"})

    with caplog.at_level(logging.DEBUG):
        with ClienteGitLab(token=token, transport=httpx.MockTransport(handler)) as gl:
            with pytest.raises(GitLabError) as exc_info:
                gl.ultimo_commit("grupo/privado", "main")

    assert isinstance(exc_info.value, ProveedorGitError)
    mensaje = str(exc_info.value)
    for texto in textos_esperados:
        assert texto in mensaje
    assert TOKEN_GITLAB_SECRETO not in mensaje
    assert "PRIVATE-TOKEN" not in mensaje
    assert TOKEN_GITLAB_SECRETO not in caplog.text


def test_cliente_gitlab_timeout_y_error_red_no_exponen_token() -> None:
    def handler_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout {TOKEN_GITLAB_SECRETO}", request=request)

    def handler_red(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"sin conexión {TOKEN_GITLAB_SECRETO}", request=request)

    with ClienteGitLab(
        token=SecretStr(TOKEN_GITLAB_SECRETO),
        transport=httpx.MockTransport(handler_timeout),
    ) as gl:
        with pytest.raises(GitLabError, match="Timeout") as exc_timeout:
            gl.ultimo_commit("grupo/docs", "main")
    assert TOKEN_GITLAB_SECRETO not in str(exc_timeout.value)

    with ClienteGitLab(
        token=SecretStr(TOKEN_GITLAB_SECRETO),
        transport=httpx.MockTransport(handler_red),
    ) as gl:
        with pytest.raises(GitLabError, match="Error de red") as exc_red:
            gl.ultimo_commit("grupo/docs", "main")
    assert TOKEN_GITLAB_SECRETO not in str(exc_red.value)


# --- Simulador GitLab y sync completo -> sin_cambios -> compare --------------------------


class _GitLabSimulado:
    """Servidor GitLab API v4 simulado en memoria sobre `httpx.MockTransport`."""

    def __init__(
        self,
        *,
        commits: dict[str, dict[str, bytes]],
        head: str,
        compare_diffs: list[dict[str, object]] | None = None,
        compare_timeout: bool = False,
        tamano_pagina: int = 100,
    ) -> None:
        self.commits = commits
        self.head = head
        self.compare_diffs = compare_diffs
        self.compare_timeout = compare_timeout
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
            lote = archivos[inicio:fin]
            next_page = str(pagina + 1) if fin < len(archivos) else ""
            tree = [{"path": p, "type": "blob"} for p in lote]
            return httpx.Response(200, headers={"X-Next-Page": next_page}, json=tree)

        if raw_path.endswith("/repository/compare"):
            if self.compare_timeout:
                return httpx.Response(
                    200, json={"compare_timeout": True, "diffs": []}
                )
            if self.compare_diffs is None:
                return httpx.Response(404, json={"message": "404 Ref Not Found"})
            return httpx.Response(
                200,
                json={
                    "compare_timeout": False,
                    "compare_same_ref": False,
                    "diffs": self.compare_diffs,
                },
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


def test_sync_gitlab_completo_sin_cambios_y_compare_con_pdf_y_md(
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = _RepoDBMemoria()
    fake = _GitLabSimulado(
        head=SHA_1,
        tamano_pagina=2,
        commits={
            SHA_1: {
                "docs/guia.md": MD_GUIA,
                "docs/manual.pdf": PDF_V1,
                "docs/viejo.md": MD_FAQ,
                "docs/antes.md": MD_RENOMBRADO,
                "docs/ignorar.txt": b"ignorar",
                "README.md": MD_NUEVO,
            },
            SHA_2: {
                "docs/guia.md": MD_GUIA,
                "docs/manual.pdf": PDF_V2,
                "docs/despues.md": MD_RENOMBRADO,
                "docs/nuevo.md": MD_NUEVO,
            },
            SHA_3: {
                "docs/guia.md": MD_GUIA,
                "docs/manual.pdf": PDF_V2,
            },
        },
    )

    with caplog.at_level(logging.INFO):
        with fake.cliente(token=SecretStr(TOKEN_GITLAB_SECRETO)) as gl:
            primero = sincronizar_repo(
                db,
                "omint",
                "grupo/subgrupo/manuales",
                "main",
                "docs",
                proveedor="gitlab",
                cliente=gl,
            )

    assert primero.modo == "completo"
    assert primero.nuevos == 4
    assert primero.errores == []
    assert "Sync GitLab" in caplog.text
    assert TOKEN_GITLAB_SECRETO not in caplog.text

    docs_v1 = db.docs_por_path()
    assert set(docs_v1.keys()) == {
        "docs/guia.md",
        "docs/manual.pdf",
        "docs/viejo.md",
        "docs/antes.md",
    }
    assert all(doc.source == "gitlab" for doc in docs_v1.values())
    assert all(doc.commit_sha == SHA_1 for doc in docs_v1.values())
    id_pdf = docs_v1["docs/manual.pdf"].id
    assert [c.page_number for c in db.chunks_por_doc[id_pdf]] == [1, 2]

    # 2. Mismo commit -> sin_cambios (solo 1 request a branches, sin tree ni raw).
    fake.pedidos.clear()
    with fake.cliente() as gl:
        segundo = sincronizar_repo(
            db,
            "omint",
            "grupo/subgrupo/manuales",
            "main",
            "docs",
            proveedor="gitlab",
            cliente=gl,
        )

    assert segundo.modo == "sin_cambios"
    assert segundo.nuevos == 0
    assert segundo.borrados == 0
    assert len(fake.pedidos) == 1
    assert "/repository/branches/main" in fake.pedidos[0]

    # 3. Nuevo commit -> compare (modifica PDF, agrega nuevo.md, borra viejo.md, renombra antes.md).
    fake.head = SHA_2
    fake.compare_diffs = [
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
            "old_path": "docs/antes.md",
            "new_path": "docs/despues.md",
            "new_file": False,
            "renamed_file": True,
            "deleted_file": False,
        },
    ]
    with fake.cliente() as gl:
        tercero = sincronizar_repo(
            db,
            "omint",
            "grupo/subgrupo/manuales",
            "main",
            "docs",
            proveedor="gitlab",
            cliente=gl,
        )

    assert tercero.modo == "compare"
    assert tercero.nuevos == 2  # nuevo.md + despues.md
    assert tercero.actualizados == 1  # manual.pdf
    assert tercero.borrados == 2  # viejo.md + antes.md
    assert tercero.errores == []

    docs_v2 = db.docs_por_path()
    assert set(docs_v2.keys()) == {
        "docs/guia.md",
        "docs/manual.pdf",
        "docs/despues.md",
        "docs/nuevo.md",
    }
    assert all(doc.source == "gitlab" for doc in docs_v2.values())
    assert all(doc.commit_sha == SHA_2 for doc in docs_v2.values())
    assert docs_v2["docs/manual.pdf"].id == id_pdf
    assert [c.page_number for c in db.chunks_por_doc[id_pdf]] == [1, 2, 3]

    # 4. compare_timeout -> cae a completo y borra archivos ausentes del árbol.
    fake.head = SHA_3
    fake.compare_timeout = True
    with fake.cliente() as gl:
        cuarto = sincronizar_repo(
            db,
            "omint",
            "grupo/subgrupo/manuales",
            "main",
            "docs",
            proveedor="gitlab",
            cliente=gl,
        )

    assert cuarto.modo == "completo"
    assert cuarto.sin_cambios == 2
    assert cuarto.borrados == 2
    assert set(db.docs_por_path().keys()) == {"docs/guia.md", "docs/manual.pdf"}


# --- Aislamiento entre proveedores del mismo cliente -------------------------------------


def test_aislamiento_gitlab_no_borra_ni_compara_docs_github_y_viceversa() -> None:
    db = _RepoDBMemoria()

    fake_gh = _GitHubSimulado(
        head=SHA_1,
        commits={
            SHA_1: {"docs/gh-a.md": MD_GUIA, "docs/gh-b.md": MD_FAQ},
            SHA_2: {"docs/gh-a.md": MD_GUIA},
        },
    )
    fake_gl = _GitLabSimulado(
        head=SHA_1,
        commits={
            SHA_1: {"docs/gl-a.md": MD_GUIA, "docs/gl-b.md": MD_FAQ},
            SHA_2: {"docs/gl-a.md": MD_GUIA},
        },
    )

    with fake_gh.cliente() as gh:
        sincronizar_repo(db, "omint", "org/manuales", "main", "docs", github=gh)
    with fake_gl.cliente() as gl:
        sincronizar_repo(
            db,
            "omint",
            "grupo/manuales",
            "main",
            "docs",
            proveedor="gitlab",
            cliente=gl,
        )

    docs_gh_antes = {
        d.path: (d.id, d.commit_sha)
        for d in db.docs.values()
        if d.source == "github"
    }
    docs_gl_antes = {
        d.path: (d.id, d.commit_sha)
        for d in db.docs.values()
        if d.source == "gitlab"
    }
    assert set(docs_gh_antes) == {"docs/gh-a.md", "docs/gh-b.md"}
    assert set(docs_gl_antes) == {"docs/gl-a.md", "docs/gl-b.md"}

    # Sync de GitLab en modo completo borra docs/gl-b.md, pero NO toca docs de GitHub.
    fake_gl.head = SHA_2
    fake_gl.compare_diffs = None
    with fake_gl.cliente() as gl:
        res_gl = sincronizar_repo(
            db,
            "omint",
            "grupo/manuales",
            "main",
            "docs",
            proveedor="gitlab",
            cliente=gl,
        )
    assert res_gl.modo == "completo"
    assert res_gl.borrados == 1

    docs_gh_despues = {
        d.path: (d.id, d.commit_sha)
        for d in db.docs.values()
        if d.source == "github"
    }
    assert docs_gh_despues == docs_gh_antes
    for doc_id, _ in docs_gh_antes.values():
        assert len(db.chunks_por_doc[doc_id]) >= 1

    # Sync de GitHub en modo completo borra docs/gh-b.md, pero NO toca docs de GitLab.
    fake_gh.head = SHA_2
    fake_gh.compare_files = None
    with fake_gh.cliente() as gh:
        res_gh = sincronizar_repo(db, "omint", "org/manuales", "main", "docs", github=gh)
    assert res_gh.modo == "completo"
    assert res_gh.borrados == 1

    docs_gl_final = {
        d.path: (d.id, d.commit_sha)
        for d in db.docs.values()
        if d.source == "gitlab"
    }
    assert set(docs_gl_final) == {"docs/gl-a.md"}
    assert docs_gl_final["docs/gl-a.md"][1] == SHA_2


def test_aislamiento_por_source_incluso_con_mismo_nombre_de_repo() -> None:
    """Las consultas de commits, borrado y update filtran por source=proveedor."""
    db = _RepoDBMemoria()
    fake_gh = _GitHubSimulado(
        head=SHA_1,
        commits={SHA_1: {"docs/gh.md": MD_GUIA}},
    )
    fake_gl = _GitLabSimulado(
        head=SHA_2,
        commits={SHA_2: {"docs/gl.md": MD_FAQ}},
    )

    with fake_gh.cliente() as gh:
        sincronizar_repo(db, "omint", "org/compartido", "main", "docs", github=gh)

    # Aunque existiera un doc github con ese repo, un sync gitlab no lo toma como commit previo ni lo borra.
    with fake_gl.cliente() as gl:
        res_gl = sincronizar_repo(
            db,
            "omint",
            "org/compartido",
            "main",
            "docs",
            proveedor="gitlab",
            cliente=gl,
        )

    assert res_gl.modo == "completo"
    assert res_gl.nuevos == 1
    assert res_gl.borrados == 0
    fuentes = {(d.source, d.path, d.commit_sha) for d in db.docs.values()}
    assert fuentes == {
        ("github", "docs/gh.md", SHA_1),
        ("gitlab", "docs/gl.md", SHA_2),
    }


# --- CLI con --proveedor y --url ---------------------------------------------------------


def test_cli_acepta_proveedor_gitlab_y_url(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db = MagicMock()
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    monkeypatch.setattr("app.services.github_sync.SessionLocal", lambda: db)

    capturado: dict[str, object] = {}

    def _fake_sync(**kwargs: object) -> ResumenSync:
        capturado.update(kwargs)
        return ResumenSync(
            repo=str(kwargs["repo"]),
            rama=str(kwargs["rama"]),
            commit_sha=SHA_1,
            modo="completo",
            nuevos=1,
            actualizados=0,
            sin_cambios=0,
            borrados=0,
            errores=[],
        )

    monkeypatch.setattr("app.services.github_sync.sincronizar_repo", _fake_sync)

    codigo = main(
        [
            "omint",
            "grupo/subgrupo/docs",
            "main",
            "docs",
            "--proveedor",
            "gitlab",
            "--url",
            "https://gitlab.miempresa.com/api/v4",
        ]
    )

    assert codigo == 0
    assert capturado["proveedor"] == "gitlab"
    assert capturado["url"] == "https://gitlab.miempresa.com/api/v4"
    assert capturado["repo"] == "grupo/subgrupo/docs"
    salida = json.loads(capsys.readouterr().out)
    assert salida["repo"] == "grupo/subgrupo/docs"
    db.close.assert_called_once()


def test_cli_rechaza_url_no_https_y_gitlab_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db = MagicMock()
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    monkeypatch.setattr("app.services.github_sync.SessionLocal", lambda: db)

    codigo_url = main(
        [
            "omint",
            "grupo/docs",
            "main",
            "--proveedor",
            "gitlab",
            "--url",
            "http://gitlab.local/api/v4",
        ]
    )
    assert codigo_url == 1
    assert "https://" in capsys.readouterr().err

    monkeypatch.setattr(
        "app.services.github_sync.sincronizar_repo",
        MagicMock(side_effect=GitLabError("GitLab respondió 401: verificá GITLAB_TOKEN.")),
    )
    codigo_err = main(["omint", "grupo/docs", "main", "--proveedor", "gitlab"])
    assert codigo_err == 1
    assert "GITLAB_TOKEN" in capsys.readouterr().err
