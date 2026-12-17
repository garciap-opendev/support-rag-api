"""Tests del sync programado de repos de GitHub (sin red ni base real)."""

import functools
import logging
import threading
import time
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
import pytest

from app.config import RepoConfig, Settings, settings
from app.database import get_db
from app.main import app
from app.services import sync_programado as modulo
from app.services.github_sync import (
    ErrorArchivo,
    GitHubError,
    GitLabError,
    ResumenSync,
    SyncEnCursoError,
)
from app.services.sync_programado import (
    NOMBRE_HILO,
    ResumenRonda,
    SyncProgramado,
    sincronizar_todos,
)

TOKEN_FALSO = "ghp_tokenFalsoQueNuncaDebeAparecer123"


def _resumen(repo: str, modo: str = "completo", errores: int = 0) -> ResumenSync:
    return ResumenSync(
        repo=repo,
        rama="main",
        commit_sha="abc123",
        modo=modo,  # type: ignore[arg-type]
        nuevos=1,
        actualizados=0,
        sin_cambios=0,
        borrados=0,
        errores=[ErrorArchivo(path=f"doc{i}.md", motivo="falla") for i in range(errores)],
    )


class FabricaSesionesFalsa:
    """Fábrica de sesiones que registra cada sesión creada y si se cerró."""

    def __init__(self) -> None:
        self.sesiones: list[MagicMock] = []

    def __call__(self) -> MagicMock:
        sesion = MagicMock(name=f"sesion{len(self.sesiones)}")
        self.sesiones.append(sesion)
        return sesion


@pytest.fixture
def config_repos(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[RepoConfig]]:
    """Dos clientes configurados, con un repo inactivo y uno con carpeta."""
    repos = {
        "omint": [
            RepoConfig(repo="org/docs", rama="main", carpeta="manuales"),
            RepoConfig(repo="org/viejo", activo=False),
            RepoConfig(repo="org/wiki", rama="develop"),
        ],
        "acme": [RepoConfig(repo="acme/kb")],
    }
    monkeypatch.setattr(settings, "repos_por_cliente", repos)
    monkeypatch.setattr(settings, "github_token", SecretStr(TOKEN_FALSO))
    return repos


@pytest.fixture
def clientes_activos(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Por defecto ambos clientes están activos; el test puede modificar el set."""
    activos = {"omint", "acme"}
    monkeypatch.setattr(modulo, "clientes_configurados_activos", lambda _db: set(activos))
    return activos


def _sin_token(caplog: pytest.LogCaptureFixture) -> None:
    assert all(TOKEN_FALSO not in r.getMessage() for r in caplog.records)
    assert TOKEN_FALSO not in caplog.text


# ---------------------------------------------------------------- configuración


@pytest.mark.parametrize("valor", [0, 5, 60, 1440])
def test_intervalo_valido(monkeypatch: pytest.MonkeyPatch, valor: int) -> None:
    monkeypatch.setenv("SYNC_INTERVALO_MINUTOS", str(valor))
    assert Settings(_env_file=None).sync_intervalo_minutos == valor


@pytest.mark.parametrize("valor", [1, 4, 1441, -1])
def test_intervalo_invalido(monkeypatch: pytest.MonkeyPatch, valor: int) -> None:
    monkeypatch.setenv("SYNC_INTERVALO_MINUTOS", str(valor))
    with pytest.raises(ValidationError) as info:
        Settings(_env_file=None)
    assert "entre 5 y 1440" in str(info.value)


def test_defaults_sync_apagado(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SYNC_INTERVALO_MINUTOS", raising=False)
    monkeypatch.delenv("SYNC_AL_ARRANCAR", raising=False)
    cfg = Settings(_env_file=None)
    assert cfg.sync_intervalo_minutos == 0
    assert cfg.sync_al_arrancar is False


# ---------------------------------------------------------------- sincronizar_todos


def test_llama_solo_repos_activos_con_argumentos_exactos(
    config_repos: dict, clientes_activos: set[str]
) -> None:
    sincronizar = MagicMock(
        side_effect=lambda _db, _c, repo, _r, _f, **_kw: _resumen(repo)
    )
    fabrica = FabricaSesionesFalsa()

    resumen = sincronizar_todos(sincronizar=sincronizar, session_factory=fabrica)

    llamadas = [c.args[1:] for c in sincronizar.call_args_list]
    assert llamadas == [
        ("omint", "org/docs", "main", "manuales"),
        ("omint", "org/wiki", "develop", None),
        ("acme", "acme/kb", "main", None),
    ]
    assert all(
        c.kwargs == {"proveedor": "github", "url": None}
        for c in sincronizar.call_args_list
    )
    assert resumen.repos == 3
    assert resumen.ok == 3


def test_saltea_cliente_inexistente_o_inactivo(
    config_repos: dict,
    clientes_activos: set[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    clientes_activos.discard("omint")
    sincronizar = MagicMock(
        side_effect=lambda _db, _c, repo, _r, _f, **_kw: _resumen(repo)
    )

    with caplog.at_level(logging.INFO, logger="app.services.sync_programado"):
        resumen = sincronizar_todos(
            sincronizar=sincronizar, session_factory=FabricaSesionesFalsa()
        )

    assert [c.args[1] for c in sincronizar.call_args_list] == ["acme"]
    assert resumen.clientes_salteados == 1
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "'omint'" in warnings[0].getMessage()


def test_errores_no_frenan_a_los_demas_repos(
    config_repos: dict,
    clientes_activos: set[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _sync(_db, _cliente, repo, _rama, _carpeta, **_kw):
        if repo == "org/docs":
            raise GitHubError("GitHub respondió 404: recurso no encontrado (org/docs).")
        if repo == "org/wiki":
            raise SyncEnCursoError("ya hay un sync")
        raise RuntimeError(f"fallo con https://x-access-token:{TOKEN_FALSO}@github.com")

    fabrica = FabricaSesionesFalsa()
    with caplog.at_level(logging.DEBUG, logger="app.services.sync_programado"):
        resumen = sincronizar_todos(sincronizar=_sync, session_factory=fabrica)

    assert resumen == ResumenRonda(
        repos=3,
        ok=0,
        sin_cambios=0,
        en_curso=1,
        errores=2,
        archivos_con_error=0,
        clientes_salteados=0,
        interrumpida=False,
        duracion_ms=resumen.duracion_ms,
    )

    gh = [r for r in caplog.records if "error de GitHub" in r.getMessage()]
    assert len(gh) == 1 and gh[0].levelno == logging.WARNING
    assert "omint" in gh[0].getMessage() and "org/docs" in gh[0].getMessage()
    assert "404" in gh[0].getMessage()

    en_curso = [r for r in caplog.records if "sync en curso" in r.getMessage()]
    assert len(en_curso) == 1 and en_curso[0].levelno == logging.INFO

    inesperados = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(inesperados) == 1
    assert "RuntimeError" in inesperados[0].getMessage()
    assert "acme/kb" in inesperados[0].getMessage()
    assert inesperados[0].exc_info is None

    # Una sesión para la consulta de clientes + una por repo; todas cerradas.
    assert len(fabrica.sesiones) == 4
    assert len({id(s) for s in fabrica.sesiones}) == 4
    for sesion in fabrica.sesiones:
        sesion.close.assert_called_once_with()

    _sin_token(caplog)


def test_cada_repo_usa_su_propia_sesion(
    config_repos: dict, clientes_activos: set[str]
) -> None:
    sesiones_usadas: list[object] = []

    def _sync(db, _c, repo, _r, _f, **_kw):
        sesiones_usadas.append(db)
        return _resumen(repo)

    fabrica = FabricaSesionesFalsa()
    sincronizar_todos(sincronizar=_sync, session_factory=fabrica)

    assert sesiones_usadas == fabrica.sesiones[1:]
    for sesion in fabrica.sesiones:
        sesion.close.assert_called_once_with()


def test_resumen_y_log_de_la_ronda(
    config_repos: dict,
    clientes_activos: set[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    resultados = {
        "org/docs": _resumen("org/docs", modo="compare", errores=2),
        "org/wiki": _resumen("org/wiki", modo="sin_cambios"),
        "acme/kb": _resumen("acme/kb", modo="completo", errores=1),
    }

    with caplog.at_level(logging.INFO, logger="app.services.sync_programado"):
        resumen = sincronizar_todos(
            sincronizar=lambda _db, _c, repo, _r, _f, **_kw: resultados[repo],
            session_factory=FabricaSesionesFalsa(),
        )

    assert (resumen.repos, resumen.ok, resumen.sin_cambios) == (3, 2, 1)
    assert (resumen.en_curso, resumen.errores, resumen.archivos_con_error) == (0, 0, 3)
    lineas = [r.getMessage() for r in caplog.records if "ronda terminada" in r.getMessage()]
    assert len(lineas) == 1
    assert (
        "repos=3 ok=2 sin_cambios=1 en_curso=0 errores=0 archivos_con_error=3"
        in lineas[0]
    )
    assert "duracion_ms=" in lineas[0]
    _sin_token(caplog)


def test_sin_repos_configurados_no_llama_a_nada(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "repos_por_cliente", {})
    sincronizar = MagicMock()
    fabrica = MagicMock()

    resumen = sincronizar_todos(sincronizar=sincronizar, session_factory=fabrica)

    assert resumen == ResumenRonda()
    sincronizar.assert_not_called()
    fabrica.assert_not_called()


def test_corta_la_ronda_entre_repos_si_se_pide_detener(
    config_repos: dict, clientes_activos: set[str]
) -> None:
    detener = threading.Event()

    def _sync(_db, _c, repo, _r, _f, **_kw):
        detener.set()
        return _resumen(repo)

    sincronizar = MagicMock(side_effect=_sync)
    resumen = sincronizar_todos(
        sincronizar=sincronizar,
        session_factory=FabricaSesionesFalsa(),
        detener=detener,
    )

    assert sincronizar.call_count == 1
    assert resumen.repos == 1
    assert resumen.interrumpida is True


def test_sync_programado_reenvia_proveedor_y_url_gitlab_y_captura_gitlab_error(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Ronda mixta GitHub + GitLab pasa proveedor/url y captura GitLabError sin exponer token."""
    token_gl = "glpat-secreto-no-filtrar-sync-programado"
    monkeypatch.setattr(settings, "gitlab_token", SecretStr(token_gl))
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {
            "omint": [
                RepoConfig(
                    repo="grupo/subgrupo/docs",
                    rama="main",
                    carpeta="manuales",
                    proveedor="gitlab",
                    url="https://gitlab.miempresa.com/api/v4",
                ),
                RepoConfig(repo="org/gh-docs", rama="main"),
            ]
        },
    )
    monkeypatch.setattr(modulo, "clientes_configurados_activos", lambda _db: {"omint"})

    llamadas: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def _sync(db, cliente_id, repo, rama, carpeta, **kwargs):
        llamadas.append(((cliente_id, repo, rama, carpeta), kwargs))
        if kwargs.get("proveedor") == "gitlab":
            raise GitLabError("GitLab respondió 401: verificá GITLAB_TOKEN.")
        return _resumen(repo)

    with caplog.at_level(logging.WARNING, logger="app.services.sync_programado"):
        resumen = sincronizar_todos(
            sincronizar=_sync, session_factory=FabricaSesionesFalsa()
        )

    assert llamadas == [
        (
            ("omint", "grupo/subgrupo/docs", "main", "manuales"),
            {"proveedor": "gitlab", "url": "https://gitlab.miempresa.com/api/v4"},
        ),
        (
            ("omint", "org/gh-docs", "main", None),
            {"proveedor": "github", "url": None},
        ),
    ]
    assert resumen.repos == 2
    assert resumen.ok == 1
    assert resumen.errores == 1
    gl_logs = [r for r in caplog.records if "error de GitLab" in r.getMessage()]
    assert len(gl_logs) == 1
    assert "grupo/subgrupo/docs" in gl_logs[0].getMessage()
    assert token_gl not in caplog.text


# ---------------------------------------------------------------- hilo


def _esperar(condicion, timeout: float = 2.0) -> bool:
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        if condicion():
            return True
        time.sleep(0.01)
    return condicion()


def test_al_arrancar_corre_una_ronda_enseguida() -> None:
    corrio = threading.Event()
    ronda = MagicMock(side_effect=lambda **_: corrio.set() or ResumenRonda())
    sync = SyncProgramado(intervalo_segundos=3600, al_arrancar=True, ronda=ronda)

    sync.iniciar()
    try:
        assert corrio.wait(2)
    finally:
        sync.detener()
    assert ronda.call_count == 1


def test_sin_al_arrancar_no_corre_antes_del_intervalo() -> None:
    ronda = MagicMock(return_value=ResumenRonda())
    sync = SyncProgramado(intervalo_segundos=3600, al_arrancar=False, ronda=ronda)

    sync.iniciar()
    try:
        time.sleep(0.2)
        ronda.assert_not_called()
    finally:
        sync.detener()


def test_detener_termina_el_hilo_rapido_con_intervalo_largo(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sync = SyncProgramado(
        intervalo_segundos=3600,
        al_arrancar=False,
        ronda=MagicMock(return_value=ResumenRonda()),
    )
    with caplog.at_level(logging.INFO, logger="app.services.sync_programado"):
        sync.iniciar()
        assert sync.vivo
        assert any(t.name == NOMBRE_HILO for t in threading.enumerate())

        inicio = time.monotonic()
        sync.detener()

    assert time.monotonic() - inicio < 1.0
    assert sync.vivo is False
    assert any("Sync programado detenido" in r.getMessage() for r in caplog.records)


def test_excepcion_en_una_ronda_no_mata_el_hilo(caplog: pytest.LogCaptureFixture) -> None:
    llamadas: list[int] = []

    def _ronda(**_):
        llamadas.append(1)
        if len(llamadas) == 1:
            raise RuntimeError(f"explotó con {TOKEN_FALSO}")
        return ResumenRonda()

    sync = SyncProgramado(intervalo_segundos=0.05, al_arrancar=True, ronda=_ronda)
    with caplog.at_level(logging.INFO, logger="app.services.sync_programado"):
        sync.iniciar()
        try:
            assert _esperar(lambda: len(llamadas) >= 2)
            assert sync.vivo
        finally:
            sync.detener()

    errores = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errores and "RuntimeError" in errores[0].getMessage()
    _sin_token(caplog)


def test_las_rondas_no_se_superponen() -> None:
    activas = 0
    maximo = 0
    cuenta = 0
    lock = threading.Lock()

    def _ronda(**_):
        nonlocal activas, maximo, cuenta
        with lock:
            activas += 1
            maximo = max(maximo, activas)
        time.sleep(0.1)  # más lento que el intervalo
        with lock:
            activas -= 1
            cuenta += 1
        return ResumenRonda()

    sync = SyncProgramado(intervalo_segundos=0.01, al_arrancar=True, ronda=_ronda)
    sync.iniciar()
    try:
        assert _esperar(lambda: cuenta >= 3)
    finally:
        sync.detener()
    assert maximo == 1


def test_detener_con_timeout_deja_warning_y_retorna(
    caplog: pytest.LogCaptureFixture,
) -> None:
    liberar = threading.Event()
    empezo = threading.Event()

    def _ronda(**_):
        empezo.set()
        liberar.wait(5)
        return ResumenRonda()

    sync = SyncProgramado(
        intervalo_segundos=3600, al_arrancar=True, ronda=_ronda, timeout_detener=0.1
    )
    with caplog.at_level(logging.INFO, logger="app.services.sync_programado"):
        sync.iniciar()
        assert empezo.wait(2)
        inicio = time.monotonic()
        sync.detener()
        assert time.monotonic() - inicio < 1.0

    try:
        assert any(
            r.levelno == logging.WARNING and "la API se apaga igual" in r.getMessage()
            for r in caplog.records
        )
    finally:
        liberar.set()
        assert _esperar(lambda: not sync.vivo)


def test_detener_sin_iniciar_no_falla() -> None:
    SyncProgramado(intervalo_segundos=60, al_arrancar=False).detener()


# ---------------------------------------------------------------- lifespan


def _preparar_lifespan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.main.init_db", MagicMock())
    monkeypatch.setattr("app.main.advertir_clientes_desconocidos", MagicMock())
    monkeypatch.setattr(settings, "precargar_modelo", False)


def _hilos_sync() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == NOMBRE_HILO]


def test_lifespan_con_intervalo_cero_no_crea_hilo(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _preparar_lifespan(monkeypatch)
    monkeypatch.setattr(settings, "sync_intervalo_minutos", 0)
    monkeypatch.setattr(
        settings, "repos_por_cliente", {"omint": [RepoConfig(repo="org/docs")]}
    )
    clase = MagicMock()
    monkeypatch.setattr("app.main.SyncProgramado", clase)

    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        with caplog.at_level(logging.INFO, logger="app.main"):
            with TestClient(app) as tc:
                assert tc.get("/health").status_code == 200
                assert _hilos_sync() == []
                assert app.state.sync_programado is None
    finally:
        app.dependency_overrides.clear()

    clase.assert_not_called()
    assert any(
        "Sync programado apagado (SYNC_INTERVALO_MINUTOS=0)" in r.getMessage()
        for r in caplog.records
    )


def test_lifespan_sin_repos_no_inicia(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _preparar_lifespan(monkeypatch)
    monkeypatch.setattr(settings, "sync_intervalo_minutos", 15)
    monkeypatch.setattr(settings, "repos_por_cliente", {})
    clase = MagicMock()
    monkeypatch.setattr("app.main.SyncProgramado", clase)

    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        with caplog.at_level(logging.INFO, logger="app.main"):
            with TestClient(app):
                assert _hilos_sync() == []
    finally:
        app.dependency_overrides.clear()

    clase.assert_not_called()
    assert any("no hay repos configurados" in r.getMessage() for r in caplog.records)


def test_lifespan_inicia_y_detiene_el_sync(
    db_falsa: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _preparar_lifespan(monkeypatch)
    monkeypatch.setattr(settings, "sync_intervalo_minutos", 15)
    monkeypatch.setattr(settings, "sync_al_arrancar", True)
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {"omint": [RepoConfig(repo="org/docs"), RepoConfig(repo="org/x", activo=False)]},
    )
    instancia = MagicMock()
    clase = MagicMock(return_value=instancia)
    monkeypatch.setattr("app.main.SyncProgramado", clase)

    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        with TestClient(app) as tc:
            assert tc.get("/health").status_code == 200
            clase.assert_called_once_with(intervalo_segundos=900, al_arrancar=True)
            instancia.iniciar.assert_called_once_with()
            instancia.detener.assert_not_called()
    finally:
        app.dependency_overrides.clear()

    instancia.detener.assert_called_once_with()


def test_lifespan_hilo_real_se_detiene_al_salir(
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Con la clase real y la ronda mockeada (sin red), el hilo vive solo dentro del with."""
    _preparar_lifespan(monkeypatch)
    monkeypatch.setattr(settings, "sync_intervalo_minutos", 5)
    monkeypatch.setattr(settings, "sync_al_arrancar", True)
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {"omint": [RepoConfig(repo="org/docs"), RepoConfig(repo="org/x", activo=False)]},
    )
    corrio = threading.Event()
    ronda = MagicMock(side_effect=lambda **_: corrio.set() or ResumenRonda())
    monkeypatch.setattr(
        "app.main.SyncProgramado", functools.partial(SyncProgramado, ronda=ronda)
    )

    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        with caplog.at_level(logging.INFO, logger="app.services.sync_programado"):
            with TestClient(app):
                assert corrio.wait(2)
                assert len(_hilos_sync()) == 1
    finally:
        app.dependency_overrides.clear()

    assert _esperar(lambda: _hilos_sync() == [])
    inicio = [r.getMessage() for r in caplog.records if "Sync programado activo" in r.getMessage()]
    assert inicio == ["Sync programado activo cada 5 min, al_arrancar=true, repos=1"]
