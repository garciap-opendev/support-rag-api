"""Tests unitarios del endpoint POST /api/repos/sync (M2-18)."""

import logging
import re
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest

from app.api.repos import MENSAJE_REPO_NO_ENCONTRADO, MENSAJE_SYNC_EN_CURSO
from app.config import RepoConfig, settings
from app.database import get_db
from app.errors import MENSAJE_ERROR_INTERNO
from app.main import app
from app.services.github_sync import (
    ErrorArchivo,
    GitHubError,
    GitLabError,
    ModoSync,
    ResumenSync,
    SyncEnCursoError,
)
from app.services.repositorios import RepoDesconocidoError

TOKEN_GITHUB_FALSO = "ghp_token_super_secreto_no_debe_aparecer_123456"
SHA_EJEMPLO = "a" * 40


def _assert_error(respuesta, status: int, codigo: str) -> dict:
    assert respuesta.status_code == status
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == codigo
    assert isinstance(cuerpo["mensaje"], str) and cuerpo["mensaje"]
    return cuerpo


def _resumen(
    *,
    repo: str = "Andony0103/rag-docs",
    rama: str = "main",
    commit_sha: str = SHA_EJEMPLO,
    modo: ModoSync = "completo",
    nuevos: int = 2,
    actualizados: int = 1,
    sin_cambios: int = 0,
    borrados: int = 0,
    errores: list[ErrorArchivo] | None = None,
) -> ResumenSync:
    return ResumenSync(
        repo=repo,
        rama=rama,
        commit_sha=commit_sha,
        modo=modo,
        nuevos=nuevos,
        actualizados=actualizados,
        sin_cambios=sin_cambios,
        borrados=borrados,
        errores=list(errores) if errores is not None else [],
    )


# --- 200 OK ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("modo", "carpeta", "contadores"),
    [
        ("completo", "docs", (3, 0, 0, 1)),
        ("compare", "docs/manuales", (1, 2, 0, 1)),
        ("sin_cambios", None, (0, 0, 0, 0)),
    ],
)
def test_sync_200_mapea_resumen_camel_case_en_los_tres_modos(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    modo: ModoSync,
    carpeta: str | None,
    contadores: tuple[int, int, int, int],
) -> None:
    """200 mapea todos los campos en camelCase para completo, compare y sin_cambios."""
    nuevos, actualizados, sin_cambios, borrados = contadores
    repo_cfg = RepoConfig(
        repo="Andony0103/rag-docs", rama="develop", carpeta=carpeta, activo=True
    )
    mock_obtener = MagicMock(return_value=repo_cfg)
    mock_sync = MagicMock(
        return_value=_resumen(
            repo=repo_cfg.repo,
            rama=repo_cfg.rama,
            modo=modo,
            nuevos=nuevos,
            actualizados=actualizados,
            sin_cambios=sin_cambios,
            borrados=borrados,
        )
    )
    monkeypatch.setattr("app.api.repos.obtener_repo_del_cliente", mock_obtener)
    monkeypatch.setattr("app.api.repos.sincronizar_repo", mock_sync)

    respuesta = client.post(
        "/api/repos/sync",
        headers=auth_headers("omint"),
        json={"repo": "Andony0103/rag-docs"},
    )

    assert respuesta.status_code == 200
    assert respuesta.json() == {
        "repo": "Andony0103/rag-docs",
        "branch": "develop",
        "folder": carpeta,
        "commitSha": SHA_EJEMPLO,
        "mode": modo,
        "nuevos": nuevos,
        "actualizados": actualizados,
        "sinCambios": sin_cambios,
        "borrados": borrados,
        "erroresCount": 0,
        "errores": [],
    }
    mock_obtener.assert_called_once_with("omint", "Andony0103/rag-docs")
    mock_sync.assert_called_once_with(
        db_falsa,
        "omint",
        "Andony0103/rag-docs",
        "develop",
        carpeta,
        proveedor="github",
        url=None,
    )


def test_sync_usa_repo_rama_y_carpeta_de_config_aunque_body_tenga_otras_mayusculas(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Llama a sincronizar_repo con repo/rama/carpeta exactos de RepoConfig, no del body."""
    repo_cfg = RepoConfig(
        repo="Andony0103/Rag-Docs", rama="release", carpeta="docs/omint", activo=True
    )
    monkeypatch.setattr(settings, "repos_por_cliente", {"omint": [repo_cfg]})
    mock_sync = MagicMock(
        return_value=_resumen(repo=repo_cfg.repo, rama=repo_cfg.rama, modo="compare")
    )
    monkeypatch.setattr("app.api.repos.sincronizar_repo", mock_sync)

    respuesta = client.post(
        "/api/repos/sync",
        headers=auth_headers("omint"),
        json={"repo": "  andony0103/RAG-DOCS  "},
    )

    assert respuesta.status_code == 200
    assert respuesta.json()["repo"] == "Andony0103/Rag-Docs"
    assert respuesta.json()["branch"] == "release"
    assert respuesta.json()["folder"] == "docs/omint"
    mock_sync.assert_called_once_with(
        db_falsa,
        "omint",
        "Andony0103/Rag-Docs",
        "release",
        "docs/omint",
        proveedor="github",
        url=None,
    )


def test_sync_200_con_errores_por_archivo_informa_errores_count(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si hubo errores por archivo, igual responde 200 con erroresCount == len(errores)."""
    repo_cfg = RepoConfig(repo="org/docs", rama="main", carpeta="docs", activo=True)
    errores = [
        ErrorArchivo(path="docs/vacio.md", motivo="El archivo .md no contiene texto."),
        ErrorArchivo(path="docs/grande.md", motivo="El archivo supera el tamaño máximo de 12 MB."),
    ]
    monkeypatch.setattr(
        "app.api.repos.obtener_repo_del_cliente", MagicMock(return_value=repo_cfg)
    )
    monkeypatch.setattr(
        "app.api.repos.sincronizar_repo",
        MagicMock(
            return_value=_resumen(
                repo="org/docs", rama="main", modo="compare", nuevos=1, errores=errores
            )
        ),
    )

    respuesta = client.post(
        "/api/repos/sync",
        headers=auth_headers("omint"),
        json={"repo": "org/docs"},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["erroresCount"] == 2
    assert cuerpo["errores"] == [
        {"path": "docs/vacio.md", "motivo": "El archivo .md no contiene texto."},
        {
            "path": "docs/grande.md",
            "motivo": "El archivo supera el tamaño máximo de 12 MB.",
        },
    ]


# --- 404 REPO_NOT_FOUND ------------------------------------------------------------------


@pytest.mark.parametrize(
    "repo_pedido",
    ["no-existe/no-existe", "org/inactivo", "org/privado-otro-cliente"],
)
def test_sync_404_repo_no_configurado_inactivo_o_de_otro_cliente(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    repo_pedido: str,
) -> None:
    """Repo no configurado, inactivo o de otro cliente -> mismo 404 REPO_NOT_FOUND."""
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {
            "omint": [
                RepoConfig(repo="org/activo", activo=True),
                RepoConfig(repo="org/inactivo", activo=False),
            ],
            "cliente-secreto": [
                RepoConfig(repo="org/privado-otro-cliente", activo=True),
            ],
        },
    )
    mock_sync = MagicMock()
    monkeypatch.setattr("app.api.repos.sincronizar_repo", mock_sync)

    respuesta = client.post(
        "/api/repos/sync",
        headers=auth_headers("omint"),
        json={"repo": repo_pedido},
    )

    cuerpo = _assert_error(respuesta, 404, "REPO_NOT_FOUND")
    assert cuerpo["mensaje"] == MENSAJE_REPO_NO_ENCONTRADO
    assert "cliente-secreto" not in cuerpo["mensaje"]
    assert repo_pedido not in cuerpo["mensaje"]
    mock_sync.assert_not_called()


def test_sync_404_cuando_obtener_repo_lanza_repo_desconocido(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mockeando obtener_repo_del_cliente -> RepoDesconocidoError se traduce a 404 REPO_NOT_FOUND."""
    monkeypatch.setattr(
        "app.api.repos.obtener_repo_del_cliente",
        MagicMock(side_effect=RepoDesconocidoError("org/ajeno")),
    )
    mock_sync = MagicMock()
    monkeypatch.setattr("app.api.repos.sincronizar_repo", mock_sync)

    respuesta = client.post(
        "/api/repos/sync",
        headers=auth_headers("omint"),
        json={"repo": "org/ajeno"},
    )

    cuerpo = _assert_error(respuesta, 404, "REPO_NOT_FOUND")
    assert cuerpo["mensaje"] == MENSAJE_REPO_NO_ENCONTRADO
    mock_sync.assert_not_called()


# --- 409 SYNC_IN_PROGRESS ----------------------------------------------------------------


def test_sync_409_cuando_ya_hay_sync_en_curso(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SyncEnCursoError -> 409 SYNC_IN_PROGRESS y loguea status=409 modo=-."""
    repo_cfg = RepoConfig(repo="org/docs", rama="main")
    monkeypatch.setattr(
        "app.api.repos.obtener_repo_del_cliente", MagicMock(return_value=repo_cfg)
    )
    monkeypatch.setattr(
        "app.api.repos.sincronizar_repo",
        MagicMock(
            side_effect=SyncEnCursoError(
                "Ya hay una sincronización en curso para 'org/docs' del cliente 'omint'."
            )
        ),
    )

    with caplog.at_level(logging.WARNING, logger="app.api.repos"):
        respuesta = client.post(
            "/api/repos/sync",
            headers=auth_headers("omint"),
            json={"repo": "org/docs"},
        )

    cuerpo = _assert_error(respuesta, 409, "SYNC_IN_PROGRESS")
    assert cuerpo["mensaje"] == MENSAJE_SYNC_EN_CURSO
    registros = [r for r in caplog.records if r.name == "app.api.repos"]
    assert len(registros) == 1
    assert re.fullmatch(
        r"Sync manual clienteId=omint repo=org/docs status=409 modo=- duracion_ms=\d+\.\d{2}",
        registros[0].getMessage(),
    )


# --- 502 GITHUB_UNAVAILABLE --------------------------------------------------------------


def test_sync_502_github_error_sin_exponer_token(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GitHubError -> 502 GITHUB_UNAVAILABLE con mensaje seguro y sin exponer GITHUB_TOKEN."""
    monkeypatch.setattr(settings, "github_token", SecretStr(TOKEN_GITHUB_FALSO))
    repo_cfg = RepoConfig(repo="org/docs", rama="main")
    monkeypatch.setattr(
        "app.api.repos.obtener_repo_del_cliente", MagicMock(return_value=repo_cfg)
    )
    detalle = "GitHub respondió 401: autenticación inválida o sin permisos; verificá GITHUB_TOKEN."
    monkeypatch.setattr(
        "app.api.repos.sincronizar_repo",
        MagicMock(side_effect=GitHubError(detalle)),
    )

    with caplog.at_level(logging.INFO, logger="app.api.repos"):
        respuesta = client.post(
            "/api/repos/sync",
            headers=auth_headers("omint"),
            json={"repo": "org/docs"},
        )

    cuerpo = _assert_error(respuesta, 502, "GITHUB_UNAVAILABLE")
    assert cuerpo["mensaje"] == f"No se pudo sincronizar con GitHub: {detalle}"
    assert TOKEN_GITHUB_FALSO not in respuesta.text
    assert TOKEN_GITHUB_FALSO not in caplog.text
    registros = [r for r in caplog.records if r.name == "app.api.repos"]
    assert len(registros) == 1
    assert registros[0].levelno == logging.WARNING
    assert re.fullmatch(
        r"Sync manual clienteId=omint repo=org/docs status=502 modo=- duracion_ms=\d+\.\d{2}",
        registros[0].getMessage(),
    )


# --- 422 VALIDATION_ERROR ----------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"repo": ""},
        {"repo": "   \t\n  "},
        {"repo": 123},
        {"repo": "owner/nombre", "rama": "main"},
        {"repo": "owner/nombre", "clienteId": "omint"},
        {"repo": "owner/nombre", "carpeta": "docs"},
    ],
)
def test_sync_422_body_invalido_o_campos_extra(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, object],
) -> None:
    """Body vacío, repo vacío/espacios/no-str o campos extra -> 422 VALIDATION_ERROR."""
    mock_sync = MagicMock()
    monkeypatch.setattr("app.api.repos.sincronizar_repo", mock_sync)

    respuesta = client.post(
        "/api/repos/sync",
        headers=auth_headers("omint"),
        json=payload,
    )

    _assert_error(respuesta, 422, "VALIDATION_ERROR")
    mock_sync.assert_not_called()


# --- 401 / 400 AUTH ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": ""}, {"Authorization": "Bearer   "}]
)
def test_sync_401_sin_token(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
) -> None:
    """Sin token Bearer -> 401 TOKEN_MISSING con WWW-Authenticate: Bearer."""
    mock_sync = MagicMock()
    monkeypatch.setattr("app.api.repos.sincronizar_repo", mock_sync)

    respuesta = client.post(
        "/api/repos/sync",
        headers=headers,
        json={"repo": "owner/nombre"},
    )

    _assert_error(respuesta, 401, "TOKEN_MISSING")
    assert respuesta.headers.get("www-authenticate") == "Bearer"
    mock_sync.assert_not_called()


def test_sync_400_cliente_desconocido(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cliente inexistente o inactivo en el token -> 400 UNKNOWN_CLIENT."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = None
    mock_sync = MagicMock()
    monkeypatch.setattr("app.api.repos.sincronizar_repo", mock_sync)

    respuesta = client.post(
        "/api/repos/sync",
        headers=auth_headers("nadie"),
        json={"repo": "owner/nombre"},
    )

    cuerpo = _assert_error(respuesta, 400, "UNKNOWN_CLIENT")
    assert "nadie" in cuerpo["mensaje"]
    mock_sync.assert_not_called()


# --- 500 INTERNAL_ERROR ------------------------------------------------------------------


def test_sync_500_excepcion_no_controlada_llega_al_handler_general(
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Excepción inesperada en sincronizar_repo -> 500 INTERNAL_ERROR genérico."""
    repo_cfg = RepoConfig(repo="org/docs", rama="main")
    detalle_interno = "fallo interno de pool psycopg"
    monkeypatch.setattr(
        "app.api.repos.obtener_repo_del_cliente", MagicMock(return_value=repo_cfg)
    )
    monkeypatch.setattr(
        "app.api.repos.sincronizar_repo",
        MagicMock(side_effect=RuntimeError(detalle_interno)),
    )

    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        cliente_500 = TestClient(app, raise_server_exceptions=False)
        with caplog.at_level(logging.ERROR, logger="app.errors"):
            respuesta = cliente_500.post(
                "/api/repos/sync",
                headers=auth_headers("omint"),
                json={"repo": "org/docs"},
            )
    finally:
        app.dependency_overrides.clear()

    cuerpo = _assert_error(respuesta, 500, "INTERNAL_ERROR")
    assert cuerpo["mensaje"] == MENSAJE_ERROR_INTERNO
    assert detalle_interno not in respuesta.text
    assert any(r.name == "app.errors" for r in caplog.records)


# --- Logs por request --------------------------------------------------------------------


def test_sync_log_por_request_en_exito_sin_token_ni_jwt(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Emite una línea `Sync manual ...` en 200 sin incluir GITHUB_TOKEN ni el JWT."""
    monkeypatch.setattr(settings, "github_token", SecretStr(TOKEN_GITHUB_FALSO))
    repo_cfg = RepoConfig(repo="org/docs", rama="main", carpeta="docs")
    monkeypatch.setattr(
        "app.api.repos.obtener_repo_del_cliente", MagicMock(return_value=repo_cfg)
    )
    monkeypatch.setattr(
        "app.api.repos.sincronizar_repo",
        MagicMock(return_value=_resumen(repo="org/docs", rama="main", modo="compare")),
    )
    headers = auth_headers("omint")
    jwt_crudo = headers["Authorization"].removeprefix("Bearer ")

    with caplog.at_level(logging.INFO, logger="app.api.repos"):
        respuesta = client.post(
            "/api/repos/sync",
            headers=headers,
            json={"repo": "org/docs"},
        )

    assert respuesta.status_code == 200
    registros = [r for r in caplog.records if r.name == "app.api.repos"]
    assert len(registros) == 1
    assert registros[0].levelno == logging.INFO
    linea = registros[0].getMessage()
    assert re.fullmatch(
        r"Sync manual clienteId=omint repo=org/docs status=200 modo=compare duracion_ms=\d+\.\d{2}",
        linea,
    )
    assert TOKEN_GITHUB_FALSO not in caplog.text
    assert jwt_crudo not in caplog.text


def test_sync_log_404_sanitiza_repo_del_body_en_una_sola_linea(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """En 404, el repo que viene del body se sanitiza a una sola línea sin saltos."""
    monkeypatch.setattr(settings, "repos_por_cliente", {})
    headers = auth_headers("omint")
    jwt_crudo = headers["Authorization"].removeprefix("Bearer ")

    with caplog.at_level(logging.WARNING, logger="app.api.repos"):
        respuesta = client.post(
            "/api/repos/sync",
            headers=headers,
            json={"repo": "malo/repo\nforged=1\r\totro"},
        )

    cuerpo = _assert_error(respuesta, 404, "REPO_NOT_FOUND")
    assert "forged" not in cuerpo["mensaje"]
    registros = [r for r in caplog.records if r.name == "app.api.repos"]
    assert len(registros) == 1
    assert registros[0].levelno == logging.WARNING
    linea = registros[0].getMessage()
    assert "\n" not in linea and "\r" not in linea
    assert "Sync manual clienteId=omint " in linea
    assert "status=404 modo=- duracion_ms=" in linea
    assert jwt_crudo not in caplog.text


def test_sync_gitlab_200_reenvia_proveedor_y_url_personalizada(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/repos/sync reenvía proveedor='gitlab' y url personalizada a sincronizar_repo."""
    repo_cfg = RepoConfig(
        repo="grupo/subgrupo/manuales",
        rama="main",
        carpeta="docs",
        proveedor="gitlab",
        url="https://gitlab.miempresa.com/api/v4",
    )
    monkeypatch.setattr(settings, "repos_por_cliente", {"omint": [repo_cfg]})
    mock_sync = MagicMock(
        return_value=_resumen(repo=repo_cfg.repo, rama="main", modo="completo")
    )
    monkeypatch.setattr("app.api.repos.sincronizar_repo", mock_sync)

    respuesta = client.post(
        "/api/repos/sync",
        headers=auth_headers("omint"),
        json={"repo": "GRUPO/Subgrupo/Manuales"},
    )

    assert respuesta.status_code == 200
    assert respuesta.json()["repo"] == "grupo/subgrupo/manuales"
    mock_sync.assert_called_once_with(
        db_falsa,
        "omint",
        "grupo/subgrupo/manuales",
        "main",
        "docs",
        proveedor="gitlab",
        url="https://gitlab.miempresa.com/api/v4",
    )


def test_sync_502_gitlab_error_sin_exponer_token(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GitLabError -> 502 GITHUB_UNAVAILABLE mencionando GitLab y sin exponer GITLAB_TOKEN."""
    token_gitlab_falso = "glpat-token_super_secreto_no_filtrar_987654"
    monkeypatch.setattr(settings, "gitlab_token", SecretStr(token_gitlab_falso))
    repo_cfg = RepoConfig(repo="grupo/docs", rama="main", proveedor="gitlab")
    monkeypatch.setattr(
        "app.api.repos.obtener_repo_del_cliente", MagicMock(return_value=repo_cfg)
    )
    detalle = "GitLab respondió 401: autenticación inválida o sin permisos; verificá GITLAB_TOKEN."
    monkeypatch.setattr(
        "app.api.repos.sincronizar_repo",
        MagicMock(side_effect=GitLabError(detalle)),
    )

    with caplog.at_level(logging.INFO, logger="app.api.repos"):
        respuesta = client.post(
            "/api/repos/sync",
            headers=auth_headers("omint"),
            json={"repo": "grupo/docs"},
        )

    cuerpo = _assert_error(respuesta, 502, "GITHUB_UNAVAILABLE")
    assert cuerpo["mensaje"] == f"No se pudo sincronizar con GitLab: {detalle}"
    assert token_gitlab_falso not in respuesta.text
    assert token_gitlab_falso not in caplog.text
