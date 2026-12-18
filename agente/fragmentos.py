"""Lectura de fragmentos por ID y cliente: backends `mcp` (SSE) y `fake`."""

import ast
import asyncio
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from mcp import ClientSession
from mcp.client.sse import sse_client

from auth import TokenInvalidoError, validar_cliente_id


@dataclass(frozen=True)
class Fragmento:
    """Fragmento de documentación leído para el cliente autenticado."""

    chunk_id: UUID
    content: str
    page_number: int | None
    chunk_index: int
    filename: str
    source: str
    repo: str | None
    path: str | None


class FragmentosNoDisponiblesError(Exception):
    """Fallo al consultar o parsear fragmentos desde el servidor MCP."""

    def __init__(self, tipo_causa: str = "MCPError") -> None:
        super().__init__("No se pudieron obtener los fragmentos de documentación.")
        self.tipo_causa = tipo_causa


class LectorFragmentos(Protocol):
    """Contrato para recuperar fragmentos pertenecientes a un `cliente_id`."""

    async def leer(self, ids: list[UUID], cliente_id: str) -> list[Fragmento]:
        """Devuelve los fragmentos encontrados en el mismo orden que `ids`."""


def _nombre_excepcion(exc: BaseException) -> str:
    """Resume el tipo de excepción (incluyendo ExceptionGroup) sin incluir su mensaje."""
    if isinstance(exc, BaseExceptionGroup):
        subtipos = sorted({_nombre_excepcion(sub) for sub in exc.exceptions})
        return f"{type(exc).__name__}({','.join(subtipos)})"
    return type(exc).__name__


def armar_consulta_fragmentos(ids: list[UUID], cliente_id: str) -> str:
    """Construye la consulta SQL fija de solo lectura con UUID canónicos y `cliente_id` escapado.

    Devuelve únicamente texto, enteros y null dentro de `json_agg` para ser compatible
    con `ast.literal_eval` sobre la salida textual de `execute_sql`.
    """
    cliente_limpio = validar_cliente_id(cliente_id)
    if not ids:
        raise ValueError("Se requiere al menos un UUID para armar la consulta.")

    uuids_canonicos = [f"'{UUID(str(uid))}'" for uid in ids]
    lista_uuids = ", ".join(uuids_canonicos)
    cliente_escapado = cliente_limpio.replace("'", "''")

    return (
        "SELECT COALESCE(json_agg(t), '[]'::json) AS fragmentos FROM (\n"
        "  SELECT c.id::text AS chunk_id, c.content, c.page_number, c.chunk_index,\n"
        "         d.filename, d.source, d.repo, d.path\n"
        "  FROM chunks c\n"
        "  JOIN documents d ON d.id = c.document_id\n"
        f"  WHERE d.client_id = '{cliente_escapado}'\n"
        f"    AND c.id IN ({lista_uuids})\n"
        ") t"
    )


def _es_entero_estricto(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def _validar_fila_fragmento(item: Any) -> Fragmento:
    """Valida el diccionario de un fragmento devuelto por `json_agg`."""
    if not isinstance(item, dict):
        raise FragmentosNoDisponiblesError(tipo_causa="InvalidFragmentItem")

    chunk_id_raw = item.get("chunk_id")
    content = item.get("content")
    page_number = item.get("page_number")
    chunk_index = item.get("chunk_index")
    filename = item.get("filename")
    source = item.get("source")
    repo = item.get("repo")
    path = item.get("path")

    if not isinstance(chunk_id_raw, str):
        raise FragmentosNoDisponiblesError(tipo_causa="InvalidChunkId")
    try:
        chunk_id = UUID(chunk_id_raw)
    except ValueError:
        raise FragmentosNoDisponiblesError(tipo_causa="InvalidChunkId") from None

    if (
        not isinstance(content, str)
        or (page_number is not None and not _es_entero_estricto(page_number))
        or not _es_entero_estricto(chunk_index)
        or not isinstance(filename, str)
        or not isinstance(source, str)
        or (repo is not None and not isinstance(repo, str))
        or (path is not None and not isinstance(path, str))
    ):
        raise FragmentosNoDisponiblesError(tipo_causa="InvalidFragmentFields")

    return Fragmento(
        chunk_id=chunk_id,
        content=content,
        page_number=page_number,
        chunk_index=chunk_index,
        filename=filename,
        source=source,
        repo=repo,
        path=path,
    )


def parsear_texto_execute_sql(texto: str) -> list[Fragmento]:
    """Parsea el texto literal de Python que devuelve `execute_sql` en `crystaldba/postgres-mcp`."""
    limpio = texto.strip()
    if not limpio or limpio == "No results" or limpio.startswith("Error:"):
        raise FragmentosNoDisponiblesError(tipo_causa="MCPErrorResponse")

    try:
        filas = ast.literal_eval(limpio)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        raise FragmentosNoDisponiblesError(tipo_causa="MCPParseError") from None

    if (
        not isinstance(filas, list)
        or len(filas) != 1
        or not isinstance(filas[0], dict)
        or "fragmentos" not in filas[0]
    ):
        raise FragmentosNoDisponiblesError(tipo_causa="UnexpectedMCPFormat")

    raw_fragmentos = filas[0]["fragmentos"]
    if not isinstance(raw_fragmentos, list):
        raise FragmentosNoDisponiblesError(tipo_causa="UnexpectedMCPFragmentsType")

    return [_validar_fila_fragmento(item) for item in raw_fragmentos]


def parsear_respuesta_execute_sql(resultado: Any) -> list[Fragmento]:
    """Valida el `CallToolResult` del SDK MCP y extrae la lista de `Fragmento`."""
    if getattr(resultado, "isError", False):
        raise FragmentosNoDisponiblesError(tipo_causa="MCPToolError")

    bloques = getattr(resultado, "content", None)
    if not isinstance(bloques, list) or not bloques:
        raise FragmentosNoDisponiblesError(tipo_causa="EmptyMCPContent")

    texto = getattr(bloques[0], "text", None)
    if not isinstance(texto, str):
        raise FragmentosNoDisponiblesError(tipo_causa="InvalidMCPContent")

    return parsear_texto_execute_sql(texto)


class LectorFragmentosMCP:
    """Cliente MCP SSE que lee fragmentos invocando únicamente `execute_sql`."""

    def __init__(self, mcp_url: str, timeout_segundos: float = 15.0) -> None:
        self._mcp_url = mcp_url
        self._timeout_segundos = timeout_segundos

    async def _llamar_execute_sql(self, sql: str) -> Any:
        async with sse_client(
            url=self._mcp_url,
            timeout=self._timeout_segundos,
            sse_read_timeout=self._timeout_segundos,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                return await session.call_tool("execute_sql", {"sql": sql})

    async def leer(self, ids: list[UUID], cliente_id: str) -> list[Fragmento]:
        cliente_limpio = validar_cliente_id(cliente_id)
        if not ids:
            return []

        sql = armar_consulta_fragmentos(ids, cliente_limpio)
        try:
            async with asyncio.timeout(self._timeout_segundos):
                resultado = await self._llamar_execute_sql(sql)
            leidos = parsear_respuesta_execute_sql(resultado)
        except (FragmentosNoDisponiblesError, TokenInvalidoError):
            raise
        except Exception as exc:
            raise FragmentosNoDisponiblesError(
                tipo_causa=_nombre_excepcion(exc)
            ) from None

        por_id = {frag.chunk_id: frag for frag in leidos}
        return [por_id[uid] for uid in ids if uid in por_id]


class LectorFragmentosFake:
    """Lector en memoria indexado por `(cliente_id, chunk_id)` para pruebas unitarias."""

    def __init__(
        self, fragmentos: dict[tuple[str, UUID], Fragmento] | None = None
    ) -> None:
        self._datos: dict[tuple[str, UUID], Fragmento] = (
            dict(fragmentos) if fragmentos is not None else {}
        )

    def agregar(self, cliente_id: str, fragmento: Fragmento) -> None:
        """Registra un fragmento para un cliente en el almacén en memoria."""
        self._datos[(cliente_id, fragmento.chunk_id)] = fragmento

    async def leer(self, ids: list[UUID], cliente_id: str) -> list[Fragmento]:
        cliente_limpio = validar_cliente_id(cliente_id)
        if not ids:
            return []
        return [
            self._datos[(cliente_limpio, uid)]
            for uid in ids
            if (cliente_limpio, uid) in self._datos
        ]
