"""Sincronización de archivos Markdown y PDF de repos de GitHub o GitLab.

No depende de HTTP ni de `REPOS_POR_CLIENTE`: recibe `repo`, `rama`, `carpeta`,
`proveedor` y `url` opcional por parámetro para que puedan invocarlo el endpoint
manual, webhooks, tareas programadas o la CLI de este mismo módulo.
"""

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import json
import logging
from pathlib import PurePosixPath
import sys
from typing import ClassVar, Literal, Protocol, runtime_checkable
from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import SecretStr
from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings, validar_url_api_git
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
GITLAB_TREE_PER_PAGE = "100"
LIMITE_ARCHIVOS_COMPARE = 300
BYTES_POR_MB = 1024 * 1024

ModoSync = Literal["sin_cambios", "compare", "completo"]


class ProveedorGitError(Exception):
    """Error al comunicarse con la API de un proveedor Git o al procesar su respuesta."""


class GitHubError(ProveedorGitError):
    """Error al comunicarse con la API de GitHub o al procesar su respuesta."""


class GitLabError(ProveedorGitError):
    """Error al comunicarse con la API de GitLab o al procesar su respuesta."""


class CompareNoDisponibleError(ProveedorGitError):
    """El proveedor no pudo comparar commits (ej. force-push, base inexistente o timeout)."""


class SyncEnCursoError(Exception):
    """Ya existe otra sincronización en curso para el mismo cliente y repositorio."""


@dataclass(frozen=True)
class ArchivoCompare:
    """Archivo informado por el endpoint `compare` del proveedor Git."""

    filename: str
    status: str
    previous_filename: str | None = None


@dataclass(frozen=True)
class ResultadoCompare:
    """Respuesta relevante del endpoint `compare` del proveedor Git."""

    status: str
    archivos: list[ArchivoCompare]


@runtime_checkable
class ProveedorGit(Protocol):
    """Interfaz común para clientes de proveedores Git (GitHub, GitLab, etc.)."""

    def __enter__(self) -> "ProveedorGit": ...

    def __exit__(self, *_exc: object) -> None: ...

    def close(self) -> None: ...

    def ultimo_commit(self, repo: str, rama: str) -> str: ...

    def arbol(self, repo: str, sha: str) -> list[str]: ...

    def comparar(self, repo: str, base: str, head: str) -> ResultadoCompare: ...

    def contenido(self, repo: str, path: str, sha: str) -> bytes: ...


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

    nombre_visible: ClassVar[str] = "GitHub"
    _setting_token: ClassVar[str] = "github_token"
    _setting_api_url: ClassVar[str] = "github_api_url"
    _setting_timeout: ClassVar[str] = "github_timeout_segundos"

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
    ) -> ProveedorGitError:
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


class ClienteGitLab:
    """Cliente liviano sobre `httpx.Client` para leer repositorios desde la API v4 de GitLab."""

    nombre_visible: ClassVar[str] = "GitLab"
    _setting_token: ClassVar[str] = "gitlab_token"
    _setting_api_url: ClassVar[str] = "gitlab_api_url"
    _setting_timeout: ClassVar[str] = "gitlab_timeout_segundos"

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
        self._api_url = (api_url or settings.gitlab_api_url).rstrip("/")
        self._timeout_segundos = (
            settings.gitlab_timeout_segundos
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

    def __enter__(self) -> "ClienteGitLab":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Cierra el `httpx.Client` interno si fue creado por esta instancia."""
        if self._cerrar_cliente:
            self._client.close()

    @staticmethod
    def _codificar_proyecto(repo: str) -> str:
        return quote(repo.strip(), safe="")

    def _headers(self, *, accept: str | None = "application/json") -> dict[str, str]:
        headers: dict[str, str] = {}
        if accept is not None:
            headers["Accept"] = accept
        if self._token is not None:
            headers["PRIVATE-TOKEN"] = self._token.get_secret_value()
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
    ) -> ProveedorGitError:
        codigo = response.status_code
        if codigo in {400, 404} and not_found_como_compare:
            return CompareNoDisponibleError(
                f"GitLab respondió {codigo}: comparación no disponible ({contexto})."
            )

        if codigo == 404:
            if self._token is None:
                return GitLabError(
                    f"GitLab respondió 404: recurso no encontrado ({contexto}); "
                    "si el proyecto es privado, configurá GITLAB_TOKEN."
                )
            return GitLabError(
                f"GitLab respondió 404: recurso no encontrado ({contexto}); "
                "verificá el repositorio, la rama o los permisos de GITLAB_TOKEN."
            )

        if codigo == 401:
            if self._token is None:
                return GitLabError(
                    "GitLab respondió 401: autenticación requerida; "
                    "configurá GITLAB_TOKEN con permiso read_api."
                )
            return GitLabError(
                "GitLab respondió 401: autenticación inválida o sin permisos; verificá GITLAB_TOKEN."
            )

        if codigo == 403:
            return GitLabError(
                "GitLab respondió 403: acceso denegado; "
                "verificá los permisos de GITLAB_TOKEN (se requiere read_api)."
            )

        if codigo == 429:
            return GitLabError(
                "GitLab respondió 429: límite de pedidos alcanzado; intentá nuevamente más tarde."
            )

        if codigo >= 500:
            return GitLabError(
                f"GitLab respondió {codigo}: error interno del servidor de GitLab ({contexto})."
            )

        return GitLabError(f"GitLab respondió {codigo} al consultar {contexto}.")

    def _get(
        self,
        ruta: str,
        *,
        contexto: str,
        params: dict[str, str] | None = None,
        accept: str | None = "application/json",
        not_found_como_compare: bool = False,
    ) -> httpx.Response:
        try:
            response = self._client.get(
                self._construir_url(ruta),
                params=params,
                headers=self._headers(accept=accept),
            )
        except httpx.TimeoutException:
            raise GitLabError(f"Timeout al consultar GitLab ({contexto}).") from None
        except httpx.HTTPError:
            raise GitLabError(f"Error de red al consultar GitLab ({contexto}).") from None

        if response.status_code >= 400:
            raise self._interpretar_error_http(
                response,
                contexto,
                not_found_como_compare=not_found_como_compare,
            )
        return response

    def _json_objeto(
        self,
        response: httpx.Response,
        contexto: str,
        *,
        error_clase: type[ProveedorGitError] = GitLabError,
    ) -> dict[str, object]:
        try:
            data = response.json()
        except ValueError:
            raise error_clase(
                f"GitLab devolvió una respuesta JSON inválida ({contexto})."
            ) from None
        if not isinstance(data, dict):
            raise error_clase(
                f"GitLab devolvió una respuesta con formato inesperado ({contexto})."
            )
        return data

    def ultimo_commit(self, repo: str, rama: str) -> str:
        """Devuelve el SHA del último commit de `rama` en `repo`."""
        proyecto_enc = self._codificar_proyecto(repo)
        rama_enc = quote(rama.strip(), safe="")
        contexto = f"rama '{rama}' de '{repo}'"
        response = self._get(
            f"projects/{proyecto_enc}/repository/branches/{rama_enc}",
            contexto=contexto,
        )
        data = self._json_objeto(response, contexto)
        commit = data.get("commit")
        sha = commit.get("id") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not sha.strip():
            raise GitLabError(f"GitLab no informó el SHA del commit ({contexto}).")
        return sha.strip()

    def arbol(self, repo: str, sha: str) -> list[str]:
        """Devuelve los paths de todos los blobs recorriendo todas las páginas (`X-Next-Page`)."""
        proyecto_enc = self._codificar_proyecto(repo)
        contexto = f"árbol '{sha}' de '{repo}'"
        paths: list[str] = []
        paginas_vistas: set[str] = {"1"}
        siguiente_pagina: str | None = None

        while True:
            params: dict[str, str] = {
                "ref": sha.strip(),
                "recursive": "true",
                "per_page": GITLAB_TREE_PER_PAGE,
            }
            if siguiente_pagina is not None:
                params["page"] = siguiente_pagina

            response = self._get(
                f"projects/{proyecto_enc}/repository/tree",
                params=params,
                contexto=contexto,
            )
            try:
                entradas = response.json()
            except ValueError:
                raise GitLabError(
                    f"GitLab devolvió una respuesta JSON inválida ({contexto})."
                ) from None
            if not isinstance(entradas, list):
                raise GitLabError(f"GitLab devolvió un árbol inválido ({contexto}).")

            for item in entradas:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "blob" and isinstance(item.get("path"), str):
                    paths.append(item["path"])

            next_header = response.headers.get("x-next-page", "").strip()
            if not next_header:
                break
            if not next_header.isdigit() or int(next_header) <= 0:
                raise GitLabError(
                    f"GitLab devolvió un encabezado X-Next-Page inválido ({contexto})."
                )
            if next_header in paginas_vistas:
                raise GitLabError(
                    f"GitLab devolvió paginación repetida en X-Next-Page ({contexto})."
                )
            paginas_vistas.add(next_header)
            siguiente_pagina = next_header

        return paths

    def comparar(self, repo: str, base: str, head: str) -> ResultadoCompare:
        """Compara `base..head` en GitLab y traduce cada diff a `ArchivoCompare`."""
        proyecto_enc = self._codificar_proyecto(repo)
        contexto = f"compare '{base}...{head}' de '{repo}'"
        response = self._get(
            f"projects/{proyecto_enc}/repository/compare",
            params={"from": base.strip(), "to": head.strip()},
            contexto=contexto,
            not_found_como_compare=True,
        )
        data = self._json_objeto(
            response, contexto, error_clase=CompareNoDisponibleError
        )
        if data.get("compare_timeout") is True or data.get("compare_overflow") is True:
            raise CompareNoDisponibleError(
                f"GitLab no completó la comparación ({contexto})."
            )

        diffs = data.get("diffs")
        if not isinstance(diffs, list):
            raise CompareNoDisponibleError(
                f"GitLab devolvió un compare inválido ({contexto})."
            )

        archivos: list[ArchivoCompare] = []
        for item in diffs:
            if not isinstance(item, dict):
                raise CompareNoDisponibleError(
                    f"GitLab devolvió un item de diff inválido ({contexto})."
                )

            new_path = item.get("new_path")
            old_path = item.get("old_path")
            new_file = bool(item.get("new_file", False))
            deleted_file = bool(item.get("deleted_file", False))
            renamed_file = bool(item.get("renamed_file", False))

            new_valido = isinstance(new_path, str) and bool(new_path.strip())
            old_valido = isinstance(old_path, str) and bool(old_path.strip())

            if deleted_file:
                path_borrado = old_path if old_valido else (new_path if new_valido else None)
                if not isinstance(path_borrado, str):
                    raise CompareNoDisponibleError(
                        f"GitLab devolvió un archivo borrado sin ruta ({contexto})."
                    )
                archivos.append(ArchivoCompare(filename=path_borrado, status="removed"))
            elif renamed_file:
                if not new_valido or not old_valido:
                    raise CompareNoDisponibleError(
                        f"GitLab devolvió un archivo renombrado incompleto ({contexto})."
                    )
                archivos.append(
                    ArchivoCompare(
                        filename=new_path,
                        status="renamed",
                        previous_filename=old_path,
                    )
                )
            elif new_file:
                if not new_valido:
                    raise CompareNoDisponibleError(
                        f"GitLab devolvió un archivo nuevo sin ruta ({contexto})."
                    )
                archivos.append(ArchivoCompare(filename=new_path, status="added"))
            else:
                if not new_valido:
                    raise CompareNoDisponibleError(
                        f"GitLab devolvió un archivo modificado sin ruta ({contexto})."
                    )
                if old_valido and old_path != new_path:
                    archivos.append(
                        ArchivoCompare(
                            filename=new_path,
                            status="renamed",
                            previous_filename=old_path,
                        )
                    )
                else:
                    archivos.append(ArchivoCompare(filename=new_path, status="modified"))

        status_compare = "identical" if data.get("compare_same_ref") is True else "ahead"
        return ResultadoCompare(status=status_compare, archivos=archivos)

    def contenido(self, repo: str, path: str, sha: str) -> bytes:
        """Descarga los bytes crudos de `path` en el commit `sha`."""
        proyecto_enc = self._codificar_proyecto(repo)
        path_enc = quote(path.lstrip("/"), safe="")
        contexto = f"archivo '{path}' en '{repo}@{sha}'"
        response = self._get(
            f"projects/{proyecto_enc}/repository/files/{path_enc}/raw",
            params={"ref": sha.strip()},
            accept="*/*",
            contexto=contexto,
        )
        return response.content


PROVEEDORES_GIT: dict[str, type[ProveedorGit]] = {
    "github": ClienteGitHub,
    "gitlab": ClienteGitLab,
}


def nombre_visible_proveedor(proveedor: str) -> str:
    """Devuelve el nombre legible del proveedor registrado (ej. `GitHub`, `GitLab`)."""
    clase = PROVEEDORES_GIT.get(proveedor.strip().lower())
    if clase is not None:
        return getattr(clase, "nombre_visible", proveedor)
    return proveedor


def crear_cliente_git(
    proveedor: str = "github",
    *,
    url: str | None = None,
) -> ProveedorGit:
    """Construye el cliente del proveedor Git configurado tomando token, URL y timeout de `settings`."""
    proveedor_norm = proveedor.strip().lower()
    clase = PROVEEDORES_GIT.get(proveedor_norm)
    if clase is None:
        soportados = ", ".join(sorted(PROVEEDORES_GIT))
        raise ProveedorGitError(
            f"Proveedor Git no soportado '{proveedor}'. Proveedores disponibles: {soportados}."
        )

    api_url_personalizada = validar_url_api_git(url) if url is not None else None
    setting_token = getattr(clase, "_setting_token", None)
    setting_api_url = getattr(clase, "_setting_api_url", None)
    setting_timeout = getattr(clase, "_setting_timeout", None)

    token = getattr(settings, setting_token, None) if setting_token else None
    api_url = (
        api_url_personalizada
        if api_url_personalizada is not None
        else (getattr(settings, setting_api_url, None) if setting_api_url else None)
    )
    timeout_segundos = (
        getattr(settings, setting_timeout, None) if setting_timeout else None
    )

    nombre_clase = getattr(clase, "__name__", None)
    fabrica = globals().get(nombre_clase, clase) if nombre_clase else clase
    return fabrica(
        token=token,
        api_url=api_url,
        timeout_segundos=timeout_segundos,
    )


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


def _commits_guardados(
    db: Session, client_id: str, repo: str, *, source: str = "github"
) -> list[str | None]:
    """Devuelve los `commit_sha` distintos guardados para `(client_id, source, repo)`."""
    return list(
        db.scalars(
            select(Document.commit_sha)
            .distinct()
            .where(
                Document.client_id == client_id,
                Document.source == source,
                Document.repo == repo,
            )
        ).all()
    )


def _borrar_documentos_por_ids(
    db: Session,
    client_id: str,
    repo: str,
    doc_ids: list[UUID],
    *,
    source: str = "github",
) -> int:
    """Borra chunks explícitamente y luego documentos del proveedor, cliente y repo indicados."""
    if not doc_ids:
        return 0
    try:
        db.execute(delete(Chunk).where(Chunk.document_id.in_(doc_ids)))
        db.execute(
            delete(Document).where(
                Document.id.in_(doc_ids),
                Document.client_id == client_id,
                Document.source == source,
                Document.repo == repo,
            )
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return len(doc_ids)


def _borrar_path_repo(
    db: Session,
    client_id: str,
    repo: str,
    path: str,
    *,
    source: str = "github",
) -> int:
    """Borra el documento del repositorio en `(client_id, source, repo, path)` si existe."""
    path_norm = _normalizar_path_para_db(path)
    doc_ids = list(
        db.scalars(
            select(Document.id).where(
                Document.client_id == client_id,
                Document.source == source,
                Document.repo == repo,
                Document.path == path_norm,
            )
        ).all()
    )
    return _borrar_documentos_por_ids(db, client_id, repo, doc_ids, source=source)


def _borrar_fuera_de_arbol(
    db: Session,
    client_id: str,
    repo: str,
    paths_actuales: set[str],
    *,
    source: str = "github",
) -> int:
    """Borra los documentos del repositorio `(client_id, source, repo)` ausentes en `paths_actuales`."""
    stmt = select(Document.id).where(
        Document.client_id == client_id,
        Document.source == source,
        Document.repo == repo,
    )
    if paths_actuales:
        stmt = stmt.where(
            or_(Document.path.is_(None), Document.path.not_in(paths_actuales))
        )
    doc_ids = list(db.scalars(stmt).all())
    return _borrar_documentos_por_ids(db, client_id, repo, doc_ids, source=source)


@dataclass
class _ContadoresSync:
    nuevos: int = 0
    actualizados: int = 0
    sin_cambios: int = 0
    borrados: int = 0


def _descargar_e_ingestar_archivo(
    *,
    db: Session,
    cliente_git: ProveedorGit,
    client_id: str,
    repo: str,
    path: str,
    head: str,
    source: str,
    contadores: _ContadoresSync,
    errores: list[ErrorArchivo],
) -> None:
    """Descarga un archivo en alcance (`.md` o `.pdf`) y lo ingesta; ante error puntual registra y continúa."""
    try:
        contenido = cliente_git.contenido(repo, path, head)
    except ProveedorGitError as exc:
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
            source=source,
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


def _log_resumen(
    client_id: str, resumen: ResumenSync, *, proveedor: str = "github"
) -> None:
    logger.info(
        "Sync %s clienteId=%s repo=%s rama=%s commit=%s modo=%s "
        "nuevos=%d actualizados=%d sin_cambios=%d borrados=%d errores=%d",
        nombre_visible_proveedor(proveedor),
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
    github: ProveedorGit | None = None,
    *,
    proveedor: str = "github",
    url: str | None = None,
    cliente: ProveedorGit | None = None,
) -> ResumenSync:
    """Sincroniza los archivos `.md` y `.pdf` en alcance de un repositorio de GitHub o GitLab."""
    repo_limpio = repo.strip()
    rama_limpia = rama.strip()
    carpeta_norm = normalizar_carpeta(carpeta)
    proveedor_norm = proveedor.strip().lower()
    if proveedor_norm not in PROVEEDORES_GIT:
        soportados = ", ".join(sorted(PROVEEDORES_GIT))
        raise ProveedorGitError(
            f"Proveedor Git no soportado '{proveedor}'. Proveedores disponibles: {soportados}."
        )

    cliente_inyectado = cliente if cliente is not None else github
    cliente_propio = cliente_inyectado is None
    cliente_git = (
        crear_cliente_git(proveedor_norm, url=url)
        if cliente_propio
        else cliente_inyectado
    )

    try:
        with _lock_sync_repo(db, client_id, repo_limpio):
            head = cliente_git.ultimo_commit(repo_limpio, rama_limpia)
            commits = _commits_guardados(db, client_id, repo_limpio, source=proveedor_norm)
            # Cierra la transacción de lectura antes de los pedidos HTTP (también en sin_cambios).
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
                _log_resumen(client_id, resumen, proveedor=proveedor_norm)
                return resumen

            resultado_compare: ResultadoCompare | None = None
            modo: ModoSync = "completo"

            if len(commits) == 1 and commits[0]:
                base = commits[0]
                try:
                    candidato = cliente_git.comparar(repo_limpio, base, head)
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
                                cliente_git=cliente_git,
                                client_id=client_id,
                                repo=repo_limpio,
                                path=archivo.filename,
                                head=head,
                                source=proveedor_norm,
                                contadores=contadores,
                                errores=errores,
                            )
                    elif archivo.status == "removed":
                        if esta_en_alcance(archivo.filename, carpeta_norm):
                            contadores.borrados += _borrar_path_repo(
                                db,
                                client_id,
                                repo_limpio,
                                archivo.filename,
                                source=proveedor_norm,
                            )
                    elif archivo.status == "renamed":
                        if archivo.previous_filename and esta_en_alcance(
                            archivo.previous_filename, carpeta_norm
                        ):
                            contadores.borrados += _borrar_path_repo(
                                db,
                                client_id,
                                repo_limpio,
                                archivo.previous_filename,
                                source=proveedor_norm,
                            )
                        if esta_en_alcance(archivo.filename, carpeta_norm):
                            _descargar_e_ingestar_archivo(
                                db=db,
                                cliente_git=cliente_git,
                                client_id=client_id,
                                repo=repo_limpio,
                                path=archivo.filename,
                                head=head,
                                source=proveedor_norm,
                                contadores=contadores,
                                errores=errores,
                            )
            else:
                modo = "completo"
                # Si arbol falla o viene truncado, ProveedorGitError se propaga antes de borrar nada.
                paths_arbol = cliente_git.arbol(repo_limpio, head)
                paths_en_alcance = [
                    p for p in paths_arbol if esta_en_alcance(p, carpeta_norm)
                ]
                for path in paths_en_alcance:
                    _descargar_e_ingestar_archivo(
                        db=db,
                        cliente_git=cliente_git,
                        client_id=client_id,
                        repo=repo_limpio,
                        path=path,
                        head=head,
                        source=proveedor_norm,
                        contadores=contadores,
                        errores=errores,
                    )
                paths_actuales = {
                    _normalizar_path_para_db(p) for p in paths_en_alcance
                }
                contadores.borrados += _borrar_fuera_de_arbol(
                    db,
                    client_id,
                    repo_limpio,
                    paths_actuales,
                    source=proveedor_norm,
                )

            # Si hubo errores, limpiamos commit_sha a NULL en todo el repo: ingest_repo_document
            # ya dejó head en los archivos que salieron bien, y si falló un archivo nuevo todos
            # quedarían en head y el próximo sync devolvería sin_cambios sin reintentarlo.
            db.execute(
                update(Document)
                .where(
                    Document.client_id == client_id,
                    Document.source == proveedor_norm,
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
            _log_resumen(client_id, resumen, proveedor=proveedor_norm)
            return resumen
    finally:
        if cliente_propio:
            cliente_git.close()


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.services.github_sync",
        description=(
            "Sincroniza los archivos .md y .pdf de un repositorio de GitHub o GitLab "
            "para un cliente."
        ),
    )
    parser.add_argument("cliente_id", help="Identificador del cliente activo en la base.")
    parser.add_argument(
        "repo",
        help="Repositorio (owner/nombre en GitHub; grupo/.../proyecto en GitLab).",
    )
    parser.add_argument("rama", help="Nombre de la rama a sincronizar (ej. main).")
    parser.add_argument(
        "carpeta",
        nargs="?",
        default=None,
        help="Carpeta opcional dentro del repositorio (ej. docs).",
    )
    parser.add_argument(
        "--proveedor",
        default="github",
        help=(
            "Proveedor Git del repositorio "
            f"({', '.join(sorted(PROVEEDORES_GIT))}; por defecto: github)."
        ),
    )
    parser.add_argument(
        "--url",
        default=None,
        help=(
            "URL base opcional de la API para instancias propias "
            "(ej. https://gitlab.miempresa.com/api/v4). Debe empezar con https://."
        ),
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

        if args.url is not None:
            validar_url_api_git(args.url)

        resumen = sincronizar_repo(
            db=db,
            client_id=args.cliente_id,
            repo=args.repo,
            rama=args.rama,
            carpeta=args.carpeta,
            proveedor=args.proveedor,
            url=args.url,
        )
    except (ProveedorGitError, SyncEnCursoError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()

    print(json.dumps(asdict(resumen), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
