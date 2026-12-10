"""Listado de repositorios de GitHub configurados por cliente (M2-15)."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.cliente_actual import cliente_id_actual
from app.database import get_db
from app.schemas import RepoResumen
from app.services.repositorios import EstadoRepo, estado_repos, repos_del_cliente

router = APIRouter(prefix="/api", tags=["repos"])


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
