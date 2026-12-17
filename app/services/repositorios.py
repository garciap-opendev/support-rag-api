"""Gestión de repositorios de GitHub o GitLab configurados por cliente.

No depende de HTTP: lee los repos configurados en `REPOS_POR_CLIENTE` y calcula
su estado de sincronización desde la tabla `documents` (sin tabla `repositorios`).
"""

from dataclasses import dataclass
from datetime import datetime
import logging

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.config import PROVEEDORES_GIT_SOPORTADOS, RepoConfig, settings
from app.models import Cliente, Document

logger = logging.getLogger(__name__)


class RepoDesconocidoError(Exception):
    """El repositorio no está configurado para el cliente o está inactivo."""

    def __init__(self, repo: str) -> None:
        super().__init__(
            f"El repositorio '{repo}' no está configurado o está inactivo para este cliente."
        )
        self.repo = repo


@dataclass(frozen=True)
class EstadoRepo:
    """Estado de sincronización de un repositorio calculado desde `documents`."""

    documentos: int = 0
    ultimo_commit_sha: str | None = None
    ultimo_sync_at: datetime | None = None


def repos_del_cliente(cliente_id: str) -> list[RepoConfig]:
    """Devuelve los repositorios configurados del cliente en el orden del JSON (incluye inactivos)."""
    return list(settings.repos_por_cliente.get(cliente_id, ()))


def obtener_repo_del_cliente(cliente_id: str, repo: str) -> RepoConfig:
    """Busca un repo activo del cliente sin distinguir mayúsculas; si no está o está inactivo lanza RepoDesconocidoError."""
    buscado = repo.strip().lower()
    for repo_cfg in repos_del_cliente(cliente_id):
        if repo_cfg.repo.lower() == buscado:
            if not repo_cfg.activo:
                raise RepoDesconocidoError(repo)
            return repo_cfg
    raise RepoDesconocidoError(repo)


def estado_repos(
    db: Session, cliente_id: str, repos: list[str]
) -> dict[str, EstadoRepo]:
    """Calcula cantidad de documentos, último commit y última fecha de sync desde `documents`.

    Ejecuta como máximo 2 consultas a la base sin importar cuántos repos se pidan.
    Si `repos` está vacío, no ejecuta ninguna consulta.
    """
    if not repos:
        return {}

    filtro = (
        Document.client_id == cliente_id,
        Document.source.in_(PROVEEDORES_GIT_SOPORTADOS),
        Document.repo.in_(repos),
    )

    conteos_filas = db.execute(
        select(
            Document.repo,
            func.count(Document.id),
            func.max(Document.created_at),
        )
        .where(*filtro)
        .group_by(Document.repo)
    ).all()

    if not conteos_filas:
        return {repo_nombre: EstadoRepo() for repo_nombre in repos}

    commits_filas = db.execute(
        select(Document.repo, Document.commit_sha)
        .ext(distinct_on(Document.repo))
        .where(*filtro)
        .order_by(Document.repo, Document.created_at.desc(), Document.id.desc())
    ).all()

    conteos: dict[str, tuple[int, datetime | None]] = {
        repo_nombre: (int(cantidad), ultimo_sync)
        for repo_nombre, cantidad, ultimo_sync in conteos_filas
        if repo_nombre is not None
    }
    commits: dict[str, str | None] = {
        repo_nombre: commit_sha
        for repo_nombre, commit_sha in commits_filas
        if repo_nombre is not None
    }

    return {
        repo_nombre: (
            EstadoRepo(
                documentos=conteos[repo_nombre][0],
                ultimo_commit_sha=commits.get(repo_nombre),
                ultimo_sync_at=conteos[repo_nombre][1],
            )
            if repo_nombre in conteos
            else EstadoRepo()
        )
        for repo_nombre in repos
    }


def clientes_configurados_activos(db: Session) -> set[str]:
    """Devuelve los clientes de `REPOS_POR_CLIENTE` que existen y están activos (una sola consulta).

    Si no hay clientes configurados, no consulta la base.
    """
    clientes_configurados = list(settings.repos_por_cliente.keys())
    if not clientes_configurados:
        return set()

    return set(
        db.scalars(
            select(Cliente.id).where(
                Cliente.id.in_(clientes_configurados),
                Cliente.activo.is_(True),
            )
        ).all()
    )


def advertir_clientes_desconocidos(db: Session) -> None:
    """Advierte por log si `REPOS_POR_CLIENTE` incluye clientes inexistentes o inactivos."""
    clientes_configurados = list(settings.repos_por_cliente.keys())
    if not clientes_configurados:
        return

    activos = clientes_configurados_activos(db)
    for cliente_id in clientes_configurados:
        if cliente_id not in activos:
            logger.warning(
                "REPOS_POR_CLIENTE: el cliente '%s' no existe o está inactivo; sus repos se ignoran.",
                cliente_id,
            )
