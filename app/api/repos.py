"""Endpoints de repositorios de GitHub o GitLab configurados por cliente."""

import logging
import time

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.cliente_actual import cliente_id_actual
from app.database import get_db
from app.errors import ApiError, ErrorCode
from app.schemas import (
    ErrorArchivoSync,
    RepoResumen,
    RepoSyncRequest,
    RepoSyncResponse,
)
from app.services.github_sync import (
    ProveedorGitError,
    SyncEnCursoError,
    nombre_visible_proveedor,
    sincronizar_repo,
)
from app.services.repositorios import (
    EstadoRepo,
    RepoDesconocidoError,
    estado_repos,
    obtener_repo_del_cliente,
    repos_del_cliente,
)

logger = logging.getLogger(__name__)

_MAX_LOG_FIELD_LEN = 120

MENSAJE_REPO_NO_ENCONTRADO = (
    "El repositorio no está configurado o está inactivo para este cliente."
)
MENSAJE_SYNC_EN_CURSO = (
    "Ya hay una sincronización en curso para este repositorio. "
    "Intentá de nuevo en unos minutos."
)

router = APIRouter(prefix="/api", tags=["repos"])


def _sanitizar_valor_log(valor: str | None) -> str:
    """Devuelve un valor seguro en una sola línea para incluir en logs."""
    if valor is None:
        return "-"
    limpio = " ".join("".join(ch if ch.isprintable() else " " for ch in valor).split())
    if not limpio:
        return "-"
    if len(limpio) > _MAX_LOG_FIELD_LEN:
        limpio = f"{limpio[:_MAX_LOG_FIELD_LEN]}..."
    if " " in limpio:
        return f'"{limpio.replace(chr(34), chr(39))}"'
    return limpio


def _log_sync_manual(
    *,
    cliente_id: str,
    repo: str,
    codigo: int,
    modo: str | None,
    duracion_ms: float,
) -> None:
    """Emite una línea de log por pedido a `POST /api/repos/sync` sin incluir tokens."""
    nivel = logging.WARNING if codigo >= 400 else logging.INFO
    logger.log(
        nivel,
        "Sync manual clienteId=%s repo=%s status=%d modo=%s duracion_ms=%.2f",
        _sanitizar_valor_log(cliente_id),
        _sanitizar_valor_log(repo),
        codigo,
        modo if modo is not None else "-",
        duracion_ms,
    )


@router.get("/repos", response_model=list[RepoResumen])
def listar_repos(
    cliente_id: str = Depends(cliente_id_actual),
    db: Session = Depends(get_db),
) -> list[RepoResumen]:
    """Lista los repositorios configurados del cliente autenticado junto con su estado."""
    repos = repos_del_cliente(cliente_id)
    if not repos:
        return []

    estados = estado_repos(db, cliente_id, [repo.repo for repo in repos])
    return [
        RepoResumen(
            repo=repo.repo,
            branch=repo.rama,
            folder=repo.carpeta,
            active=repo.activo,
            documentsCount=estados.get(repo.repo, EstadoRepo()).documentos,
            lastCommitSha=estados.get(repo.repo, EstadoRepo()).ultimo_commit_sha,
            lastSyncAt=estados.get(repo.repo, EstadoRepo()).ultimo_sync_at,
        )
        for repo in repos
    ]


@router.post("/repos/sync", response_model=RepoSyncResponse)
def sincronizar_repositorio(
    cuerpo: RepoSyncRequest,
    cliente_id: str = Depends(cliente_id_actual),
    db: Session = Depends(get_db),
) -> RepoSyncResponse:
    """Sincroniza los archivos `.md` y `.pdf` de un repositorio configurado del cliente autenticado."""
    inicio = time.perf_counter()

    try:
        repo_cfg = obtener_repo_del_cliente(cliente_id, cuerpo.repo)
    except RepoDesconocidoError as exc:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_sync_manual(
            cliente_id=cliente_id,
            repo=cuerpo.repo,
            codigo=status.HTTP_404_NOT_FOUND,
            modo=None,
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            ErrorCode.REPO_NOT_FOUND,
            MENSAJE_REPO_NO_ENCONTRADO,
        ) from exc

    try:
        resumen = sincronizar_repo(
            db,
            cliente_id,
            repo_cfg.repo,
            repo_cfg.rama,
            repo_cfg.carpeta,
            proveedor=repo_cfg.proveedor,
            url=repo_cfg.url,
        )
    except SyncEnCursoError as exc:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_sync_manual(
            cliente_id=cliente_id,
            repo=repo_cfg.repo,
            codigo=status.HTTP_409_CONFLICT,
            modo=None,
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_409_CONFLICT,
            ErrorCode.SYNC_IN_PROGRESS,
            MENSAJE_SYNC_EN_CURSO,
        ) from exc
    except ProveedorGitError as exc:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_sync_manual(
            cliente_id=cliente_id,
            repo=repo_cfg.repo,
            codigo=status.HTTP_502_BAD_GATEWAY,
            modo=None,
            duracion_ms=duracion_ms,
        )
        proveedor_nombre = nombre_visible_proveedor(repo_cfg.proveedor)
        raise ApiError(
            status.HTTP_502_BAD_GATEWAY,
            ErrorCode.GITHUB_UNAVAILABLE,
            f"No se pudo sincronizar con {proveedor_nombre}: {exc}",
        ) from exc

    duracion_ms = (time.perf_counter() - inicio) * 1000
    _log_sync_manual(
        cliente_id=cliente_id,
        repo=repo_cfg.repo,
        codigo=status.HTTP_200_OK,
        modo=resumen.modo,
        duracion_ms=duracion_ms,
    )

    return RepoSyncResponse(
        repo=resumen.repo,
        branch=resumen.rama,
        folder=repo_cfg.carpeta,
        commitSha=resumen.commit_sha,
        mode=resumen.modo,
        nuevos=resumen.nuevos,
        actualizados=resumen.actualizados,
        sinCambios=resumen.sin_cambios,
        borrados=resumen.borrados,
        erroresCount=len(resumen.errores),
        errores=[
            ErrorArchivoSync(path=error.path, motivo=error.motivo)
            for error in resumen.errores
        ],
    )
