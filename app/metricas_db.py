"""Métricas de base de datos por request: consultas y bytes entre la API y la base.

- Los listeners de SQLAlchemy cuentan cada ejecución en el cursor y estiman los bytes
  enviados (SQL + parámetros) y recibidos (valores de las filas tal como llegan).
- El middleware abre un contexto por request y al final emite una sola línea de log.

Los bytes son el tamaño del contenido, no los bytes reales de red: no incluyen el
overhead del protocolo de Postgres ni TLS. Nunca se loguea el SQL, los parámetros,
el clienteId, el contenido de los documentos ni la DATABASE_URL.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, time as hora
from decimal import Decimal
import json
import logging
import time
from typing import Any
from uuid import UUID

from sqlalchemy import event
from sqlalchemy.engine import Engine
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

RUTA_DESCONOCIDA = "-"


@dataclass
class MetricasRequest:
    """Acumulado de un request.

    Es mutable a propósito: los endpoints sync corren en el threadpool con una copia del
    contexto, así que se modifica este objeto (compartido) en lugar de volver a hacer
    `set` sobre el ContextVar.
    """

    consultas: int = 0
    bytes_enviados: int = 0
    bytes_recibidos: int = 0


_metricas_actuales: ContextVar[MetricasRequest | None] = ContextVar(
    "metricas_db", default=None
)


def metricas_actuales() -> MetricasRequest | None:
    """Métricas del request en curso, o None si no hay un contexto abierto."""
    return _metricas_actuales.get()


@contextmanager
def medir_request() -> Iterator[MetricasRequest]:
    """Abre un contexto de métricas vacío y lo cierra al salir."""
    metricas = MetricasRequest()
    token = _metricas_actuales.set(metricas)
    try:
        yield metricas
    finally:
        _metricas_actuales.reset(token)


def _es_numero(valor: Any) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool)


def tamano_valor(valor: Any) -> int:
    """Bytes aproximados que ocupa un valor al mandarlo a la base.

    Las listas de números se miden como el texto `[a,b,...]` con que pgvector manda
    los vectores. Lo que no se reconoce se mide por su texto en UTF-8.
    """
    if valor is None:
        return 0
    if isinstance(valor, bool):
        return 1
    if isinstance(valor, str):
        return len(valor.encode("utf-8"))
    if isinstance(valor, (bytes, bytearray)):
        return len(valor)
    if isinstance(valor, memoryview):
        return valor.nbytes
    if isinstance(valor, (int, float, Decimal)):
        return len(str(valor))
    if isinstance(valor, UUID):
        return 36
    if isinstance(valor, (datetime, date, hora)):
        return len(valor.isoformat())
    if isinstance(valor, dict):
        return len(json.dumps(valor, ensure_ascii=False, default=str).encode("utf-8"))
    if hasattr(valor, "tolist"):  # arreglos de numpy
        return tamano_valor(valor.tolist())
    if isinstance(valor, (list, tuple)):
        if all(_es_numero(v) for v in valor):
            return len("[" + ",".join(str(float(v)) for v in valor) + "]")
        return sum(tamano_valor(v) for v in valor)
    return len(str(valor).encode("utf-8"))


def tamano_parametros(parametros: Any, executemany: bool = False) -> int:
    """Bytes de los parámetros de una ejecución; en un executemany suma todos los juegos.

    En el modo "insertmanyvalues" (un INSERT con varias filas en VALUES) SQLAlchemy
    avisa executemany=True pero pasa un solo dict aplanado: se mide por sus valores.
    """
    if parametros is None:
        return 0
    if isinstance(parametros, dict):
        return sum(tamano_valor(v) for v in parametros.values())
    if executemany:
        return sum(tamano_parametros(juego) for juego in parametros)
    if isinstance(parametros, (list, tuple)):
        return sum(tamano_valor(v) for v in parametros)
    return tamano_valor(parametros)


def bytes_recibidos_del_cursor(cursor: Any) -> int:
    """Suma el largo de cada valor del resultado tal como llegó del servidor.

    Usa `cursor.pgresult` de psycopg 3; con otro driver (o si falla) devuelve 0.
    """
    resultado = getattr(cursor, "pgresult", None)
    if resultado is None:
        return 0
    try:
        total = 0
        for fila in range(resultado.ntuples):
            for columna in range(resultado.nfields):
                valor = resultado.get_value(fila, columna)
                if valor is not None:
                    total += len(valor)
        return total
    except Exception:
        return 0


def _antes_de_ejecutar(
    _conn: Any,
    _cursor: Any,
    statement: str,
    parameters: Any,
    _context: Any,
    executemany: bool,
) -> None:
    metricas = _metricas_actuales.get()
    if metricas is None:
        return
    try:
        metricas.consultas += 1
        metricas.bytes_enviados += len(statement.encode("utf-8")) + tamano_parametros(
            parameters, executemany=executemany
        )
    except Exception:
        # Las métricas nunca hacen fallar una consulta.
        logger.warning("No se pudieron medir los bytes enviados de una consulta.")


def _despues_de_ejecutar(
    _conn: Any,
    cursor: Any,
    _statement: str,
    _parameters: Any,
    _context: Any,
    _executemany: bool,
) -> None:
    metricas = _metricas_actuales.get()
    if metricas is None:
        return
    metricas.bytes_recibidos += bytes_recibidos_del_cursor(cursor)


def registrar_listeners(engine: Engine) -> None:
    """Engancha los contadores al engine (si ya estaban, no los duplica)."""
    if not event.contains(engine, "before_cursor_execute", _antes_de_ejecutar):
        event.listen(engine, "before_cursor_execute", _antes_de_ejecutar)
    if not event.contains(engine, "after_cursor_execute", _despues_de_ejecutar):
        event.listen(engine, "after_cursor_execute", _despues_de_ejecutar)


def _plantilla_ruta(scope: Scope) -> str:
    """Plantilla de la ruta (`/api/documents/{document_id}`), nunca la URL real."""
    ruta = scope.get("route")
    plantilla = getattr(ruta, "path", None)
    return plantilla if isinstance(plantilla, str) and plantilla else RUTA_DESCONOCIDA


class MiddlewareMetricasDB:
    """Middleware ASGI: una línea `Metricas DB ...` por request HTTP."""

    def __init__(self, app: ASGIApp, habilitado: Callable[[], bool] = lambda: True) -> None:
        self.app = app
        self.habilitado = habilitado

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.habilitado():
            await self.app(scope, receive, send)
            return

        inicio = time.perf_counter()
        # Si sale una excepción sin respuesta, la termina devolviendo un 500.
        status_http = 500

        async def enviar(mensaje: Message) -> None:
            nonlocal status_http
            if mensaje["type"] == "http.response.start":
                status_http = mensaje["status"]
            await send(mensaje)

        with medir_request() as metricas:
            try:
                await self.app(scope, receive, enviar)
            finally:
                logger.info(
                    "Metricas DB metodo=%s ruta=%s status=%d consultas=%d "
                    "bytes_enviados=%d bytes_recibidos=%d duracion_ms=%.2f",
                    scope.get("method", "-"),
                    _plantilla_ruta(scope),
                    status_http,
                    metricas.consultas,
                    metricas.bytes_enviados,
                    metricas.bytes_recibidos,
                    (time.perf_counter() - inicio) * 1000,
                )
