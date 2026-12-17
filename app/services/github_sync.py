"""Sincronización de archivos Markdown y PDF de un repositorio de GitHub.

No depende de HTTP ni de `REPOS_POR_CLIENTE`: recibe `repo`, `rama` y `carpeta`
por parámetro para que puedan invocarlo el endpoint manual (M2-18), webhooks,
tareas programadas o la CLI de este mismo módulo.
"""

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import json
import logging
from pathlib import PurePosixPath
import sys
from typing import Literal
from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import SecretStr
from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models import Chunk, Cliente, Document
from app.services.ingestion import (
    IngestionError,
    ingest_repo_document,
    normalizar_path_repo,
)
from app.services.md_extractor import InvalidMDError, MDWithoutTextError
from app.services.pdf_extractor import InvalidPDFError, PDFWithoutTextError
from app.services.tipos_archivo import EXTENSIONES_PERMITIDAS, TipoNoPermitidoError

logger = logging.getLogger(__name__)

GITHUB_API_VERSION = "2022-11-28"
ACCEPT_GITHUB_JSON = "application/vnd.github+json"
ACCEPT_GITHUB_RAW = "application/vnd.github.raw+json"
LIMITE_ARCHIVOS_COMPARE = 300
BYTES_POR_MB = 1024 * 1024

ModoSync = Literal["sin_cambios", "compare", "completo"]


class GitHubError(Exception):
    """Error al comunicarse con la API de GitHub o al procesar su respuesta."""


class CompareNoDisponibleError(GitHubError):
    """GitHub respondió 404 al comparar commits (ej. force-push o base inexistente)."""


class SyncEnCursoError(Exception):
    """Ya existe otra sincronización en curso para el mismo cliente y repositorio."""


@dataclass(frozen=True)
class ArchivoCompare:
    """Archivo informado por el endpoint `compare` de GitHub."""

    filename: str
    status: str
    previous_filename: str | None = None


@dataclass(frozen=True)
class ResultadoCompare:
    """Respuesta relevante del endpoint `compare` de GitHub."""

    status: str
    archivos: list[ArchivoCompare]


@dataclass(frozen=True)
class ErrorArchivo:
    """Error ocurrido al descargar o ingestar un archivo puntual del repositorio."""

    path: str
    motivo: str


@dataclass(frozen=True)
class ResumenSync:
    """Resumen de una ejecución de `sincronizar_repo`."""

    repo: str
    rama: str
    commit_sha: str
    modo: ModoSync
    nuevos: int
    actualizados: int
    sin_cambios: int
    borrados: int
    errores: list[ErrorArchivo]


def _normalizar_token(token: SecretStr | str | None) -> SecretStr | None:
    """Convierte un token vacío o de solo espacios en `None` y lo envuelve en `SecretStr`."""
    if token is None:
        return None
    raw = token.get_secret_value() if isinstance(token, SecretStr) else token
    limpio = raw.strip()
    return SecretStr(limpio) if limpio else None


def normalizar_carpeta(carpeta: str | None) -> str | None:
    """Normaliza `carpeta` con `strip()` y quitando `/` de los extremos; vacía equivale a `None`."""
    if carpeta is None:
        return None
    limpia = carpeta.strip().strip("/")
    return limpia or None


def esta_en_alcance(path: str, carpeta: str | None = None) -> bool:
    """Indica si `path` termina en `.md` o `.pdf` (sin distinguir mayúsculas) y está dentro de `carpeta`."""
    if not isinstance(path, str):
        return False
    limpio = path.strip().lstrip("/")
    if not limpio or limpio.endswith("/"):
        return False
    if PurePosixPath(limpio).suffix.lower() not in EXTENSIONES_PERMITIDAS:
        return False

    carpeta_norm = normalizar_carpeta(carpeta)
    if carpeta_norm is None:
        return True
    return limpio == carpeta_norm or limpio.startswith(f"{carpeta_norm}/")


def _normalizar_path_para_db(path: str) -> str:
    """Normaliza un path igual que `ingest_repo_document` para compararlo con `Document.path`."""
    try:
        return normalizar_path_repo(path)
    except ValueError:
        return path.strip().lstrip("/")


class ClienteGitHub:
    """Cliente liviano sobre `httpx.Client` para leer repositorios desde la API de GitHub."""

    def __init__(
        self,
        *,
        token: SecretStr | str | None = None,
        api_url: str | None = None,
        timeout_segundos: float | None = None,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._token = _normalizar_token(token)
        self._api_url = (api_url or settings.github_api_url).rstrip("/")
        self._timeout_segundos = (
            settings.github_timeout_segundos
            if timeout_segundos is None
            else timeout_segundos
        )
        self._cerrar_cliente = client is None
        if client is not None:
            self._client = client
        else:
            self._client = httpx.Client(
                timeout=self._timeout_segundos,
                transport=transport,
            )

    def __enter__(self) -> "ClienteGitHub":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Cierra el `httpx.Client` interno si fue creado por esta instancia."""
        if self._cerrar_cliente:
            self._client.close()

    def _headers(self, *, accept: str = ACCEPT_GITHUB_JSON) -> dict[str, str]:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        }
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token.get_secret_value()}"
        return headers

    def _construir_url(self, ruta: str) -> str:
        ruta_limpia = ruta.lstrip("/")
        base = str(self._client.base_url).rstrip("/") if self._client.base_url else ""
        prefijo = base or self._api_url
        return f"{prefijo}/{ruta_limpia}"

    def _interpretar_error_http(
        self,
        response: httpx.Response,
        contexto: str,
        *,
        not_found_como_compare: bool = False,
    ) -> GitHubError:
        codigo = response.status_code
        if codigo == 404:
            if not_found_como_compare:
                return CompareNoDisponibleError(
                    f"GitHub respondió 404: comparación no disponible ({contexto})."
                )
            return GitHubError(f"GitHub respondió 404: recurso no encontrado ({contexto}).")

        if codigo == 401:
            return GitHubError(
                "GitHub respondió 401: autenticación inválida o sin permisos; verificá GITHUB_TOKEN."
            )

        if codigo == 403:
            es_rate_limit = (
                response.headers.get("x-ratelimit-remaining") == "0"
                or "retry-after" in response.headers
                or "rate limit" in response.text.lower()
            )
            if es_rate_limit:
                if self._token is None:
                    return GitHubError(
                        "GitHub respondió 403: límite de pedidos alcanzado; configurá GITHUB_TOKEN."
                    )
                return GitHubError("GitHub respondió 403: límite de pedidos alcanzado.")
            return GitHubError(
                "GitHub respondió 403: acceso denegado; verificá los permisos de GITHUB_TOKEN."
            )

        if codigo == 429:
            return GitHubError(
                "GitHub respondió 429: límite de pedidos alcanzado; intentá nuevamente más tarde."
            )

        if codigo >= 500:
            return GitHubError(
                f"GitHub respondió {codigo}: error interno del servidor de GitHub ({contexto})."
            )

        return GitHubError(f"GitHub respondió {codigo} al consultar {contexto}.")

    def _get(
        self,
        ruta: str,
        *,
        contexto: str,
        params: dict[str, str] | None = None,
        accept: str = ACCEPT_GITHUB_JSON,
        not_found_como_compare: bool = False,
    ) -> httpx.Response:
        try:
            response = self._client.get(
                self._construir_url(ruta),
                params=params,
                headers=self._headers(accept=accept),
            )
        except httpx.TimeoutException:
            raise GitHubError(f"Timeout al consultar GitHub ({contexto}).") from None
        except httpx.HTTPError:
            raise GitHubError(f"Error de red al consultar GitHub ({contexto}).") from None

        if response.status_code >= 400:
            raise self._interpretar_error_http(
                response,
                contexto,
                not_found_como_compare=not_found_como_compare,
            )
        return response

    def _json(self, response: httpx.Response, contexto: str) -> dict[str, object]:
        try:
            data = response.json()
        except ValueError:
            raise GitHubError(
                f"GitHub devolvió una respuesta JSON inválida ({contexto})."
            ) from None
        if not isinstance(data, dict):
            raise GitHubError(
                f"GitHub devolvió una respuesta con formato inesperado ({contexto})."
            )
        return data

    def ultimo_commit(self, repo: str, rama: str) -> str:
        """Devuelve el SHA del último commit de `rama` en `repo`."""
        repo_enc = quote(repo.strip(), safe="/")
        rama_enc = quote(rama.strip(), safe="")
        contexto = f"rama '{rama}' de '{repo}'"
        response = self._get(
            f"repos/{repo_enc}/branches/{rama_enc}",
            contexto=contexto,
        )
        data = self._json(response, contexto)
        commit = data.get("commit")
        sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not sha.strip():
            raise GitHubError(f"GitHub no informó el SHA del commit ({contexto}).")
        return sha.strip()

    def arbol(self, repo: str, sha: str) -> list[str]:
        """Devuelve los paths de todos los blobs del árbol recursivo en `sha`."""
        repo_enc = quote(repo.strip(), safe="/")
        sha_enc = quote(sha.strip(), safe="")
        contexto = f"árbol '{sha}' de '{repo}'"
        response = self._get(
            f"repos/{repo_enc}/git/trees/{sha_enc}",
            params={"recursive": "1"},
            contexto=contexto,
        )
        data = self._json(response, contexto)
        if data.get("truncated") is True:
            raise GitHubError(
                f"El árbol de '{repo}' vino truncado por GitHub; no se puede sincronizar de forma segura."
            )
        entradas = data.get("tree")
        if not isinstance(entradas, list):
            raise GitHubError(f"GitHub devolvió un árbol inválido ({contexto}).")

        paths: list[str] = []
        for item in entradas:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "blob" and isinstance(item.get("path"), str):
                paths.append(item["path"])
        return paths

    def comparar(self, repo: str, base: str, head: str) -> ResultadoCompare:
        """Compara `base...head` y devuelve el estado y la lista de archivos modificados."""
        repo_enc = quote(repo.strip(), safe="/")
        base_enc = quote(base.strip(), safe="")
        head_enc = quote(head.strip(), safe="")
        contexto = f"compare '{base}...{head}' de '{repo}'"
        response = self._get(
            f"repos/{repo_enc}/compare/{base_enc}...{head_enc}",
            contexto=contexto,
            not_found_como_compare=True,
        )
        data = self._json(response, contexto)
        status = data.get("status")
        files = data.get("files", [])
        if not isinstance(status, str) or not isinstance(files, list):
            raise GitHubError(f"GitHub devolvió un compare inválido ({contexto}).")

        archivos: list[ArchivoCompare] = []
        for item in files:
            if not isinstance(item, dict):
                continue
            filename = item.get("filename")
            file_status = item.get("status")
            prev = item.get("previous_filename")
            if isinstance(filename, str) and isinstance(file_status, str):
                archivos.append(
                    ArchivoCompare(
                        filename=filename,
                        status=file_status,
                        previous_filename=prev if isinstance(prev, str) else None,
                    )
                )
        return ResultadoCompare(status=status, archivos=archivos)

    def contenido(self, repo: str, path: str, sha: str) -> bytes:
        """Descarga los bytes crudos de `path` en el commit `sha`."""
        repo_enc = quote(repo.strip(), safe="/")
        path_enc = quote(path.lstrip("/"), safe="/")
        contexto = f"archivo '{path}' en '{repo}@{sha}'"
        response = self._get(
            f"repos/{repo_enc}/contents/{path_enc}",
            params={"ref": sha.strip()},
            accept=ACCEPT_GITHUB_RAW,
            contexto=contexto,
        )
        return response.content


@contextmanager
def _lock_sync_repo(db: Session, client_id: str, repo: str) -> Iterator[None]:
    """Toma un advisory lock de Postgres por `(client_id, repo)` en una conexión dedicada.

    No usa la conexión de `db` porque la sesión la devuelve al pool en cada commit.
    Hace commit inmediato tras `pg_try_advisory_lock` para no dejar una transacción
    abierta durante los pedidos HTTP (el advisory lock es de sesión, no de transacción).
    """
    clave = f"github_sync:{client_id}:{repo.lower()}"
    conn = db.get_bind().connect()
    adquirido = False
    try:
        adquirido = bool(
            conn.execute(
                text("SELECT pg_try_advisory_lock(hashtext(:clave))"),
                {"clave": clave},
            ).scalar()
        )
        conn.commit()
        if not adquirido:
            raise SyncEnCursoError(
                f"Ya hay una sincronización en curso para '{repo}' del cliente '{client_id}'."
            )
        yield
    finally:
        try:
            if adquirido:
                conn.execute(
                    text("SELECT pg_advisory_unlock(hashtext(:clave))"),
                    {"clave": clave},
                )
                conn.commit()
        finally:
            conn.close()


def _commits_guardados(db: Session, client_id: str, repo: str) -> list[str | None]:
    """Devuelve los `commit_sha` distintos guardados para `(client_id, 'github', repo)`."""
    return list(
        db.scalars(
            select(Document.commit_sha)
            .distinct()
            .where(
                Document.client_id == client_id,
                Document.source == "github",
                Document.repo == repo,
            )
        ).all()
    )


def _borrar_documentos_por_ids(
    db: Session,
    client_id: str,
    repo: str,
    doc_ids: list[UUID],
) -> int:
    """Borra chunks explícitamente y luego documentos de GitHub de ese cliente y repo."""
    if not doc_ids:
        return 0
    try:
        db.execute(delete(Chunk).where(Chunk.document_id.in_(doc_ids)))
        db.execute(
            delete(Document).where(
                Document.id.in_(doc_ids),
                Document.client_id == client_id,
                Document.source == "github",
                Document.repo == repo,
            )
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return len(doc_ids)


def _borrar_path_repo(db: Session, client_id: str, repo: str, path: str) -> int:
    """Borra el documento de GitHub en `(client_id, repo, path)` si existe."""
    path_norm = _normalizar_path_para_db(path)
    doc_ids = list(
        db.scalars(
            select(Document.id).where(
                Document.client_id == client_id,
                Document.source == "github",
                Document.repo == repo,
                Document.path == path_norm,
            )
        ).all()
    )
    return _borrar_documentos_por_ids(db, client_id, repo, doc_ids)


def _borrar_fuera_de_arbol(
    db: Session,
    client_id: str,
    repo: str,
    paths_actuales: set[str],
) -> int:
    """Borra los documentos de GitHub de `(client_id, repo)` ausentes en `paths_actuales`."""
    stmt = select(Document.id).where(
        Document.client_id == client_id,
        Document.source == "github",
        Document.repo == repo,
    )
    if paths_actuales:
        stmt = stmt.where(
            or_(Document.path.is_(None), Document.path.not_in(paths_actuales))
        )
    doc_ids = list(db.scalars(stmt).all())
    return _borrar_documentos_por_ids(db, client_id, repo, doc_ids)


@dataclass
class _ContadoresSync:
    nuevos: int = 0
    actualizados: int = 0
    sin_cambios: int = 0
    borrados: int = 0


def _descargar_e_ingestar_archivo(
    *,
    db: Session,
    github: ClienteGitHub,
    client_id: str,
    repo: str,
    path: str,
    head: str,
    contadores: _ContadoresSync,
    errores: list[ErrorArchivo],
) -> None:
    """Descarga un archivo en alcance (`.md` o `.pdf`) y lo ingesta; ante error puntual registra y continúa."""
    try:
        contenido = github.contenido(repo, path, head)
    except GitHubError as exc:
        db.rollback()
        errores.append(ErrorArchivo(path=path, motivo=str(exc)))
        return

    max_bytes = settings.max_upload_mb * BYTES_POR_MB
    if len(contenido) > max_bytes:
        errores.append(
            ErrorArchivo(
                path=path,
                motivo=f"El archivo supera el tamaño máximo de {settings.max_upload_mb} MB.",
            )
        )
        return

    try:
        resultado = ingest_repo_document(
            db=db,
            client_id=client_id,
            repo=repo,
            path=path,
            commit_sha=head,
            file_bytes=contenido,
        )
    except (
        IngestionError,
        ValueError,
        TipoNoPermitidoError,
        MDWithoutTextError,
        InvalidMDError,
        PDFWithoutTextError,
        InvalidPDFError,
    ) as exc:
        db.rollback()
        errores.append(ErrorArchivo(path=path, motivo=str(exc)))
        return

    if resultado.accion == "creado":
        contadores.nuevos += 1
    elif resultado.accion == "actualizado":
        contadores.actualizados += 1
    else:
        contadores.sin_cambios += 1


def _log_resumen(client_id: str, resumen: ResumenSync) -> None:
    logger.info(
        "Sync GitHub clienteId=%s repo=%s rama=%s commit=%s modo=%s "
        "nuevos=%d actualizados=%d sin_cambios=%d borrados=%d errores=%d",
        client_id,
        resumen.repo,
        resumen.rama,
        resumen.commit_sha,
        resumen.modo,
        resumen.nuevos,
        resumen.actualizados,
        resumen.sin_cambios,
        resumen.borrados,
        len(resumen.errores),
    )


def sincronizar_repo(
    db: Session,
    client_id: str,
    repo: str,
    rama: str,
    carpeta: str | None = None,
    github: ClienteGitHub | None = None,
) -> ResumenSync:
    """Sincroniza los archivos `.md` y `.pdf` en alcance de un repositorio de GitHub para un cliente."""
    repo_limpio = repo.strip()
    rama_limpia = rama.strip()
    carpeta_norm = normalizar_carpeta(carpeta)

    cliente_propio = github is None
    cliente_gh = (
        ClienteGitHub(
            token=settings.github_token,
            api_url=settings.github_api_url,
            timeout_segundos=settings.github_timeout_segundos,
        )
        if cliente_propio
        else github
    )

    try:
        with _lock_sync_repo(db, client_id, repo_limpio):
            head = cliente_gh.ultimo_commit(repo_limpio, rama_limpia)
            commits = _commits_guardados(db, client_id, repo_limpio)
            # Cierra la transacción de lectura antes de los pedidos a GitHub (también en sin_cambios).
            db.rollback()

            if len(commits) == 1 and commits[0] == head:
                resumen = ResumenSync(
                    repo=repo_limpio,
                    rama=rama_limpia,
                    commit_sha=head,
                    modo="sin_cambios",
                    nuevos=0,
                    actualizados=0,
                    sin_cambios=0,
                    borrados=0,
                    errores=[],
                )
                _log_resumen(client_id, resumen)
                return resumen

            resultado_compare: ResultadoCompare | None = None
            modo: ModoSync = "completo"

            if len(commits) == 1 and commits[0]:
                base = commits[0]
                try:
                    candidato = cliente_gh.comparar(repo_limpio, base, head)
                except CompareNoDisponibleError:
                    candidato = None

                if (
                    candidato is not None
                    and candidato.status == "ahead"
                    and len(candidato.archivos) < LIMITE_ARCHIVOS_COMPARE
                ):
                    resultado_compare = candidato
                    modo = "compare"

            contadores = _ContadoresSync()
            errores: list[ErrorArchivo] = []

            if modo == "compare" and resultado_compare is not None:
                for archivo in resultado_compare.archivos:
                    if archivo.status in {"added", "modified", "changed", "copied"}:
                        if esta_en_alcance(archivo.filename, carpeta_norm):
                            _descargar_e_ingestar_archivo(
                                db=db,
                                github=cliente_gh,
                                client_id=client_id,
                                repo=repo_limpio,
                                path=archivo.filename,
                                head=head,
                                contadores=contadores,
                                errores=errores,
                            )
                    elif archivo.status == "removed":
                        if esta_en_alcance(archivo.filename, carpeta_norm):
                            contadores.borrados += _borrar_path_repo(
                                db, client_id, repo_limpio, archivo.filename
                            )
                    elif archivo.status == "renamed":
                        if archivo.previous_filename and esta_en_alcance(
                            archivo.previous_filename, carpeta_norm
                        ):
                            contadores.borrados += _borrar_path_repo(
                                db, client_id, repo_limpio, archivo.previous_filename
                            )
                        if esta_en_alcance(archivo.filename, carpeta_norm):
                            _descargar_e_ingestar_archivo(
                                db=db,
                                github=cliente_gh,
                                client_id=client_id,
                                repo=repo_limpio,
                                path=archivo.filename,
                                head=head,
                                contadores=contadores,
                                errores=errores,
                            )
            else:
                modo = "completo"
                # Si arbol falla o viene truncado, GitHubError se propaga antes de borrar nada.
                paths_arbol = cliente_gh.arbol(repo_limpio, head)
                paths_en_alcance = [
                    p for p in paths_arbol if esta_en_alcance(p, carpeta_norm)
                ]
                for path in paths_en_alcance:
                    _descargar_e_ingestar_archivo(
                        db=db,
                        github=cliente_gh,
                        client_id=client_id,
                        repo=repo_limpio,
                        path=path,
                        head=head,
                        contadores=contadores,
                        errores=errores,
                    )
                paths_actuales = {
                    _normalizar_path_para_db(p) for p in paths_en_alcance
                }
                contadores.borrados += _borrar_fuera_de_arbol(
                    db, client_id, repo_limpio, paths_actuales
                )

            # Si hubo errores, limpiamos commit_sha a NULL en todo el repo: ingest_repo_document
            # ya dejó head en los archivos que salieron bien, y si falló un archivo nuevo todos
            # quedarían en head y el próximo sync devolvería sin_cambios sin reintentarlo.
            db.execute(
                update(Document)
                .where(
                    Document.client_id == client_id,
                    Document.source == "github",
                    Document.repo == repo_limpio,
                )
                .values(commit_sha=None if errores else head)
            )
            db.commit()

            resumen = ResumenSync(
                repo=repo_limpio,
                rama=rama_limpia,
                commit_sha=head,
                modo=modo,
                nuevos=contadores.nuevos,
                actualizados=contadores.actualizados,
                sin_cambios=contadores.sin_cambios,
                borrados=contadores.borrados,
                errores=errores,
            )
            _log_resumen(client_id, resumen)
            return resumen
    finally:
        if cliente_propio:
            cliente_gh.close()


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.services.github_sync",
        description="Sincroniza los archivos .md y .pdf de un repositorio de GitHub para un cliente.",
    )
    parser.add_argument("cliente_id", help="Identificador del cliente activo en la base.")
    parser.add_argument("repo", help="Repositorio en formato owner/nombre.")
    parser.add_argument("rama", help="Nombre de la rama a sincronizar (ej. main).")
    parser.add_argument(
        "carpeta",
        nargs="?",
        default=None,
        help="Carpeta opcional dentro del repositorio (ej. docs).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Punto de entrada CLI para ejecutar una sincronización manual desde la terminal."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = _construir_parser().parse_args(argv)

    db = SessionLocal()
    try:
        cliente = db.get(Cliente, args.cliente_id)
        if cliente is None or not cliente.activo:
            print(
                f"Error: el cliente '{args.cliente_id}' no existe o está inactivo.",
                file=sys.stderr,
            )
            return 1

        resumen = sincronizar_repo(
            db=db,
            client_id=args.cliente_id,
            repo=args.repo,
            rama=args.rama,
            carpeta=args.carpeta,
        )
    except (GitHubError, SyncEnCursoError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()

    print(json.dumps(asdict(resumen), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
