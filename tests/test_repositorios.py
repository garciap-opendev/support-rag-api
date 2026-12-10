"""Tests unitarios de configuración, servicio y endpoint de repositorios por cliente (M2-15)."""

from datetime import UTC, datetime
import json
import logging
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.config import RepoConfig, Settings, settings
from app.models import Cliente
from app.services.repositorios import (
    EstadoRepo,
    RepoDesconocidoError,
    advertir_clientes_desconocidos,
    estado_repos,
    obtener_repo_del_cliente,
    repos_del_cliente,
)

_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_TEST = "test-only-jwt-secret-key-with-at-least-32-bytes"


def _crear_settings(**kwargs: object) -> Settings:
    """Instancia Settings sin leer `.env`, con valores mínimos válidos."""
    return Settings(
        _env_file=None,
        database_url=_DATABASE_URL_TEST,
        jwt_secret=_SECRETO_TEST,
        **kwargs,
    )


def _assert_error(respuesta, status: int, codigo: str) -> dict:
    assert respuesta.status_code == status
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == codigo
    return cuerpo


# --- Configuración (REPOS_POR_CLIENTE) ---------------------------------------------------


def test_config_repos_json_valido_desde_entorno(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parsea JSON válido desde REPOS_POR_CLIENTE con valores por defecto y normalización."""
    payload = {
        "omint": [
            {"repo": "owner/nombre", "rama": "develop", "carpeta": "/docs/manuales/"},
            {"repo": "owner/otro"},
            {"repo": "owner/viejo", "carpeta": "/", "activo": False},
        ],
        "demo": [{"repo": "owner/nombre"}],
    }
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_TEST)
    monkeypatch.setenv("REPOS_POR_CLIENTE", json.dumps(payload))

    cfg = Settings(_env_file=None)

    assert list(cfg.repos_por_cliente.keys()) == ["omint", "demo"]
    omint_repos = cfg.repos_por_cliente["omint"]
    assert len(omint_repos) == 3
    assert omint_repos[0] == RepoConfig(
        repo="owner/nombre", rama="develop", carpeta="docs/manuales", activo=True
    )
    assert omint_repos[1] == RepoConfig(
        repo="owner/otro", rama="main", carpeta=None, activo=True
    )
    assert omint_repos[2] == RepoConfig(
        repo="owner/viejo", rama="main", carpeta=None, activo=False
    )
    # Mismo repo en dos clientes distintos está permitido.
    assert cfg.repos_por_cliente["demo"] == [
        RepoConfig(repo="owner/nombre", rama="main", carpeta=None, activo=True)
    ]


@pytest.mark.parametrize("valor_env", [None, "", "   ", "\t\n"])
def test_config_repos_vacio_o_ausente_da_diccionario_vacio(
    monkeypatch: pytest.MonkeyPatch, valor_env: str | None
) -> None:
    """Si REPOS_POR_CLIENTE falta o está vacío, queda en {}."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_TEST)
    if valor_env is None:
        monkeypatch.delenv("REPOS_POR_CLIENTE", raising=False)
    else:
        monkeypatch.setenv("REPOS_POR_CLIENTE", valor_env)

    cfg = Settings(_env_file=None)
    assert cfg.repos_por_cliente == {}


@pytest.mark.parametrize(
    "repo_invalido",
    ["malo", "", "   ", "/sin-owner", "sin-nombre/", "a/b/c", "owner/con espacio"],
)
def test_config_repo_formato_invalido_falla_con_cliente_y_repo(
    repo_invalido: str,
) -> None:
    """Rechaza repos que no cumplan owner/nombre indicando cliente y repo."""
    with pytest.raises(ValidationError) as exc_info:
        _crear_settings(repos_por_cliente={"omint": [{"repo": repo_invalido}]})

    texto = str(exc_info.value)
    assert "omint" in texto
    assert repo_invalido in texto


def test_config_repo_repetido_mismo_cliente_sin_distinguir_mayusculas_falla() -> None:
    """Un mismo repo repetido para el mismo cliente (case-insensitive) falla."""
    with pytest.raises(ValidationError) as exc_info:
        _crear_settings(
            repos_por_cliente={
                "omint": [
                    {"repo": "Owner/Docs"},
                    {"repo": "owner/docs"},
                ]
            }
        )

    texto = str(exc_info.value)
    assert "omint" in texto
    assert "owner/docs" in texto


def test_config_mismo_repo_en_dos_clientes_distintos_ok() -> None:
    """Dos clientes distintos pueden referenciar el mismo repositorio."""
    cfg = _crear_settings(
        repos_por_cliente={
            "omint": [{"repo": "org/shared"}],
            "demo": [{"repo": "org/shared"}],
        }
    )
    assert cfg.repos_por_cliente["omint"][0].repo == "org/shared"
    assert cfg.repos_por_cliente["demo"][0].repo == "org/shared"


@pytest.mark.parametrize("clave_invalida", ["", "   ", " omint "])
def test_config_clave_cliente_vacia_o_con_espacios_falla(clave_invalida: str) -> None:
    """Rechaza claves de cliente vacías, solo espacios o con espacios alrededor."""
    with pytest.raises(ValidationError):
        _crear_settings(repos_por_cliente={clave_invalida: [{"repo": "owner/repo"}]})


def test_config_rama_por_defecto_y_no_vacia() -> None:
    """rama por defecto es 'main' y no puede estar vacía ni ser solo espacios."""
    assert RepoConfig(repo="owner/repo").rama == "main"
    with pytest.raises(ValidationError):
        RepoConfig(repo="owner/repo", rama="   ")


@pytest.mark.parametrize(
    ("entrada", "esperada"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("/", None),
        ("///", None),
        ("/docs/", "docs"),
        ("/docs/sub/", "docs/sub"),
        ("docs", "docs"),
    ],
)
def test_config_carpeta_normalizada(entrada: str | None, esperada: str | None) -> None:
    """Quita barras al principio y al final de carpeta; si queda vacía es None."""
    assert RepoConfig(repo="owner/repo", carpeta=entrada).carpeta == esperada


def test_config_repo_rechaza_campos_extra() -> None:
    """extra='forbid' detecta typos como 'branch' en lugar de 'rama'."""
    with pytest.raises(ValidationError):
        _crear_settings(
            repos_por_cliente={"omint": [{"repo": "owner/repo", "branch": "main"}]}
        )


def test_config_json_malformado_falla_sin_exponer_valor_completo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ante JSON inválido el error dice JSON inválido y no vuelca el contenido crudo."""
    valor_malo = '{"omint": [valor-crudo-que-no-debe-aparecer-en-error'
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_TEST)
    monkeypatch.setenv("REPOS_POR_CLIENTE", valor_malo)

    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None)

    texto = str(exc_info.value)
    assert "JSON inválido" in texto
    assert "valor-crudo-que-no-debe-aparecer-en-error" not in texto


def test_config_json_que_no_es_objeto_falla(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un JSON válido que no es un objeto (ej. lista) falla al cargar Settings."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_TEST)
    monkeypatch.setenv("REPOS_POR_CLIENTE", '["owner/repo"]')

    with pytest.raises(ValidationError, match="objeto JSON"):
        Settings(_env_file=None)


# --- Servicio (app/services/repositorios.py) ---------------------------------------------


def test_repos_del_cliente_respeta_orden_e_incluye_inactivos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Devuelve los repos en el orden configurado (incluyendo inactivos) y [] si no tiene."""
    r1 = RepoConfig(repo="org/uno", carpeta="docs")
    r2 = RepoConfig(repo="org/dos", activo=False)
    r3 = RepoConfig(repo="org/tres", rama="develop")
    monkeypatch.setattr(settings, "repos_por_cliente", {"omint": [r1, r2, r3]})

    assert repos_del_cliente("omint") == [r1, r2, r3]
    assert repos_del_cliente("sin-repos") == []


def test_obtener_repo_del_cliente_case_insensitive_y_errores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Busca sin distinguir mayúsculas; inactivo o de otro cliente lanza RepoDesconocidoError."""
    activo = RepoConfig(repo="Org/Manuales", rama="main", carpeta="docs")
    inactivo = RepoConfig(repo="Org/Viejo", activo=False)
    otro_cliente = RepoConfig(repo="Org/PrivadoOtro")
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {"omint": [activo, inactivo], "otro-cliente-secreto": [otro_cliente]},
    )

    assert obtener_repo_del_cliente("omint", "org/manuales") == activo
    assert obtener_repo_del_cliente("omint", "ORG/MANUALES") == activo

    with pytest.raises(RepoDesconocidoError):
        obtener_repo_del_cliente("omint", "org/viejo")

    with pytest.raises(RepoDesconocidoError) as exc_info:
        obtener_repo_del_cliente("omint", "org/privadootro")
    assert "otro-cliente-secreto" not in str(exc_info.value)


def test_estado_repos_lista_vacia_no_consulta_la_base() -> None:
    """Si la lista de repos está vacía, estado_repos devuelve {} con 0 consultas."""
    db = MagicMock()
    assert estado_repos(db, "omint", []) == {}
    db.execute.assert_not_called()


def test_advertir_clientes_desconocidos_loguea_warning_para_faltantes_o_inactivos(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Loguea un warning por cada cliente que no existe o está inactivo, sin volcar los repos."""
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {
            "omint": [RepoConfig(repo="org/secreto-no-loguear")],
            "no-existe": [RepoConfig(repo="org/x")],
            "inactivo": [RepoConfig(repo="org/y")],
        },
    )
    db = MagicMock()
    db.scalars.return_value.all.return_value = ["omint"]

    with caplog.at_level(logging.WARNING, logger="app.services.repositorios"):
        advertir_clientes_desconocidos(db)

    mensajes = [r.getMessage() for r in caplog.records]
    assert mensajes == [
        "REPOS_POR_CLIENTE: el cliente 'no-existe' no existe o está inactivo; sus repos se ignoran.",
        "REPOS_POR_CLIENTE: el cliente 'inactivo' no existe o está inactivo; sus repos se ignoran.",
    ]
    assert "secreto-no-loguear" not in caplog.text
    db.scalars.assert_called_once()


def test_advertir_clientes_desconocidos_sin_warnings_si_todos_existen(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No emite ningún warning si todos los clientes configurados están activos."""
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {"omint": [RepoConfig(repo="org/docs")]},
    )
    db = MagicMock()
    db.scalars.return_value.all.return_value = ["omint"]

    with caplog.at_level(logging.WARNING, logger="app.services.repositorios"):
        advertir_clientes_desconocidos(db)

    assert caplog.records == []
    db.scalars.assert_called_once()


def test_advertir_clientes_desconocidos_vacio_no_consulta_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si REPOS_POR_CLIENTE está vacío, no ejecuta ninguna consulta."""
    monkeypatch.setattr(settings, "repos_por_cliente", {})
    db = MagicMock()

    advertir_clientes_desconocidos(db)

    db.scalars.assert_not_called()
    db.execute.assert_not_called()


# --- Endpoint GET /api/repos -------------------------------------------------------------


def test_get_repos_devuelve_repos_del_cliente_en_orden_con_estado(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """200 OK con los repos configurados del cliente del token y su estado calculado."""
    fecha = datetime(2026, 12, 10, 13, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {
            "omint": [
                RepoConfig(repo="owner/nombre", rama="main", carpeta="docs", activo=True),
                RepoConfig(repo="owner/inactivo", rama="develop", carpeta=None, activo=False),
            ]
        },
    )

    mock_estado = MagicMock(
        return_value={
            "owner/nombre": EstadoRepo(
                documentos=12, ultimo_commit_sha="a1b2c3", ultimo_sync_at=fecha
            ),
            "owner/inactivo": EstadoRepo(),
        }
    )
    monkeypatch.setattr("app.api.repos.estado_repos", mock_estado)

    respuesta = client.get("/api/repos", headers=auth_headers("omint"))

    assert respuesta.status_code == 200
    assert respuesta.json() == [
        {
            "repo": "owner/nombre",
            "branch": "main",
            "folder": "docs",
            "active": True,
            "documentsCount": 12,
            "lastCommitSha": "a1b2c3",
            "lastSyncAt": "2026-12-10T13:00:00Z",
        },
        {
            "repo": "owner/inactivo",
            "branch": "develop",
            "folder": None,
            "active": False,
            "documentsCount": 0,
            "lastCommitSha": None,
            "lastSyncAt": None,
        },
    ]
    mock_estado.assert_called_once_with(
        db_falsa, "omint", ["owner/nombre", "owner/inactivo"]
    )
    db_falsa.get.assert_called_once_with(Cliente, "omint")


def test_get_repos_cliente_sin_repos_devuelve_lista_vacia_sin_consultar_estado(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cliente sin repos responde 200 [] sin ejecutar consultas de estado en documents."""
    monkeypatch.setattr(settings, "repos_por_cliente", {})
    mock_estado = MagicMock()
    monkeypatch.setattr("app.api.repos.estado_repos", mock_estado)

    respuesta = client.get("/api/repos", headers=auth_headers("omint"))

    assert respuesta.status_code == 200
    assert respuesta.json() == []
    mock_estado.assert_not_called()
    db_falsa.execute.assert_not_called()


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": ""}, {"Authorization": "Bearer   "}]
)
def test_get_repos_sin_token_401(
    client: TestClient, db_falsa: MagicMock, headers: dict[str, str]
) -> None:
    """Sin token Bearer responde 401 TOKEN_MISSING con WWW-Authenticate: Bearer."""
    respuesta = client.get("/api/repos", headers=headers)

    _assert_error(respuesta, 401, "TOKEN_MISSING")
    assert respuesta.headers.get("www-authenticate") == "Bearer"
    db_falsa.execute.assert_not_called()


def test_get_repos_cliente_desconocido_400(
    client: TestClient, db_falsa: MagicMock, auth_headers
) -> None:
    """Si el clienteId del token no existe o está inactivo, responde 400 UNKNOWN_CLIENT."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = None

    respuesta = client.get("/api/repos", headers=auth_headers("nadie"))

    cuerpo = _assert_error(respuesta, 400, "UNKNOWN_CLIENT")
    assert "nadie" in cuerpo["mensaje"]
    db_falsa.execute.assert_not_called()


def test_get_repos_aislamiento_entre_clientes(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un token de 'otro' no ve los repos de 'omint', ni pasando clienteId por query."""
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {"omint": [RepoConfig(repo="omint/privado")]},
    )

    respuesta = client.get("/api/repos?clienteId=omint", headers=auth_headers("otro"))

    assert respuesta.status_code == 200
    assert respuesta.json() == []
    db_falsa.execute.assert_not_called()
