"""Sync programado de los repos de GitHub o GitLab configurados en `REPOS_POR_CLIENTE`.

Un hilo de fondo corre cada `SYNC_INTERVALO_MINUTOS` una ronda que llama a
`sincronizar_repo` para cada repo activo de cada cliente activo. Las rondas
son secuenciales y nunca se superponen. El advisory lock de `sincronizar_repo`
evita choques con el sync manual (`POST /api/repos/sync`) o con otros procesos:
el que llega segundo recibe `SyncEnCursoError` y se saltea.
"""

from collections.abc import Callable
from dataclasses import dataclass
import logging
import threading
import time
import traceback

from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.services.github_sync import (
    ProveedorGitError,
    ResumenSync,
    SyncEnCursoError,
    nombre_visible_proveedor,
    sincronizar_repo,
)
from app.services.repositorios import clientes_configurados_activos

logger = logging.getLogger(__name__)

NOMBRE_HILO = "sync-programado"

FuncionSync = Callable[..., ResumenSync]
FabricaSesiones = Callable[[], Session]


@dataclass
class ResumenRonda:
    """Contadores de una ronda del sync programado."""

    repos: int = 0
    ok: int = 0
    sin_cambios: int = 0
    en_curso: int = 0
    errores: int = 0
    archivos_con_error: int = 0
    clientes_salteados: int = 0
    interrumpida: bool = False
    duracion_ms: float = 0.0


def contar_repos_activos() -> int:
    """Cuenta los repos activos de `REPOS_POR_CLIENTE` (sin consultar la base)."""
    return sum(
        1
        for repos in settings.repos_por_cliente.values()
        for repo_cfg in repos
        if repo_cfg.activo
    )


def _log_traceback_sin_mensaje(exc: BaseException, contexto: str) -> None:
    """Loguea en DEBUG solo los frames del traceback, nunca el mensaje de la excepción
    (podría incluir URLs o headers con datos sensibles)."""
    if logger.isEnabledFor(logging.DEBUG):
        frames = "".join(traceback.format_tb(exc.__traceback__))
        logger.debug("%s (tipo=%s):\n%s", contexto, type(exc).__name__, frames)


def _log_ronda(resumen: ResumenRonda) -> None:
    logger.info(
        "Sync programado ronda terminada repos=%d ok=%d sin_cambios=%d en_curso=%d "
        "errores=%d archivos_con_error=%d clientes_salteados=%d interrumpida=%s "
        "duracion_ms=%.1f",
        resumen.repos,
        resumen.ok,
        resumen.sin_cambios,
        resumen.en_curso,
        resumen.errores,
        resumen.archivos_con_error,
        resumen.clientes_salteados,
        "true" if resumen.interrumpida else "false",
        resumen.duracion_ms,
    )


def sincronizar_todos(
    *,
    sincronizar: FuncionSync = sincronizar_repo,
    session_factory: FabricaSesiones = SessionLocal,
    detener: threading.Event | None = None,
) -> ResumenRonda:
    """Corre una ronda: sincroniza cada repo activo de cada cliente activo, en el orden del JSON.

    Usa una sesión nueva por repo. Ningún error de un repo frena a los demás. Si `detener`
    se activa, la ronda corta antes del siguiente repo (el repo en curso termina).
    """
    resumen = ResumenRonda()
    configurados = settings.repos_por_cliente
    if not configurados:
        return resumen

    inicio = time.perf_counter()

    db = session_factory()
    try:
        activos = clientes_configurados_activos(db)
    finally:
        db.close()

    for cliente_id, repos in configurados.items():
        if resumen.interrumpida:
            break
        if cliente_id not in activos:
            resumen.clientes_salteados += 1
            logger.warning(
                "Sync programado: el cliente '%s' no existe o está inactivo; se saltean sus repos.",
                cliente_id,
            )
            continue

        for repo_cfg in repos:
            if not repo_cfg.activo:
                logger.debug(
                    "Sync programado: repo inactivo clienteId=%s repo=%s, se saltea.",
                    cliente_id,
                    repo_cfg.repo,
                )
                continue
            if detener is not None and detener.is_set():
                resumen.interrumpida = True
                break

            resumen.repos += 1
            db = session_factory()
            try:
                resultado = sincronizar(
                    db,
                    cliente_id,
                    repo_cfg.repo,
                    repo_cfg.rama,
                    repo_cfg.carpeta,
                    proveedor=repo_cfg.proveedor,
                    url=repo_cfg.url,
                )
            except SyncEnCursoError:
                resumen.en_curso += 1
                logger.info(
                    "Sync programado: ya hay un sync en curso clienteId=%s repo=%s, se saltea.",
                    cliente_id,
                    repo_cfg.repo,
                )
            except ProveedorGitError as exc:
                resumen.errores += 1
                logger.warning(
                    "Sync programado: error de %s clienteId=%s repo=%s: %s",
                    nombre_visible_proveedor(repo_cfg.proveedor),
                    cliente_id,
                    repo_cfg.repo,
                    exc,
                )
            except Exception as exc:
                resumen.errores += 1
                logger.error(
                    "Sync programado: error inesperado clienteId=%s repo=%s tipo=%s",
                    cliente_id,
                    repo_cfg.repo,
                    type(exc).__name__,
                )
                _log_traceback_sin_mensaje(exc, "Traceback del error del sync programado")
            else:
                if resultado.modo == "sin_cambios":
                    resumen.sin_cambios += 1
                else:
                    resumen.ok += 1
                resumen.archivos_con_error += len(resultado.errores)
            finally:
                db.close()

    resumen.duracion_ms = (time.perf_counter() - inicio) * 1000
    _log_ronda(resumen)
    return resumen


class SyncProgramado:
    """Hilo de fondo que corre `sincronizar_todos` cada `intervalo_segundos`, sin superponer rondas."""

    def __init__(
        self,
        intervalo_segundos: float,
        al_arrancar: bool,
        ronda: Callable[..., ResumenRonda] = sincronizar_todos,
        timeout_detener: float = 30.0,
    ) -> None:
        self.intervalo_segundos = intervalo_segundos
        self.al_arrancar = al_arrancar
        self._ronda = ronda
        self.timeout_detener = timeout_detener
        self._evento = threading.Event()
        self._hilo: threading.Thread | None = None

    @property
    def vivo(self) -> bool:
        return self._hilo is not None and self._hilo.is_alive()

    def iniciar(self) -> None:
        """Arranca el hilo de fondo (no bloquea). Llamarlo con el hilo ya vivo no hace nada."""
        if self.vivo:
            return
        self._evento.clear()
        self._hilo = threading.Thread(
            target=self._loop, name=NOMBRE_HILO, daemon=True
        )
        self._hilo.start()
        logger.info(
            "Sync programado activo cada %g min, al_arrancar=%s, repos=%d",
            self.intervalo_segundos / 60,
            "true" if self.al_arrancar else "false",
            contar_repos_activos(),
        )

    def detener(self) -> None:
        """Pide parar el hilo y espera hasta `timeout_detener`; si sigue vivo, la API se apaga igual."""
        self._evento.set()
        hilo = self._hilo
        if hilo is None:
            return
        hilo.join(self.timeout_detener)
        if hilo.is_alive():
            logger.warning(
                "Sync programado: el hilo sigue terminando un sync después de %g s; "
                "la API se apaga igual.",
                self.timeout_detener,
            )
        else:
            logger.info("Sync programado detenido.")
            self._hilo = None

    def _loop(self) -> None:
        if self.al_arrancar and not self._evento.is_set():
            self._ronda_segura()
        while not self._evento.wait(self.intervalo_segundos):
            self._ronda_segura()

    def _ronda_segura(self) -> None:
        try:
            self._ronda(detener=self._evento)
        except Exception as exc:
            logger.error(
                "Sync programado: la ronda falló (tipo=%s); se reintenta en la próxima vuelta.",
                type(exc).__name__,
            )
            _log_traceback_sin_mensaje(exc, "Traceback del fallo de la ronda")
