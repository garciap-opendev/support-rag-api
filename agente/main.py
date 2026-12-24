"""Servicio FastAPI del agente de respuesta (`GET /health`, `POST /responder` y `POST /reescribir`)."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import time
from typing import Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from starlette.exceptions import HTTPException as StarletteHTTPException

from auth import TokenInvalidoError, WWW_AUTHENTICATE_BEARER, cliente_id_actual
from citas import extraer_citas
from config import settings
from errores import (
    ApiError,
    ErrorCode,
    api_error_handler,
    http_exception_handler,
    unhandled_exception_handler,
    validation_exception_handler,
)
from fragmentos import (
    FragmentosNoDisponiblesError,
    LectorFragmentos,
    LectorFragmentosFake,
    LectorFragmentosMCP,
)
from historial import armar_mensaje_reescritura, limpiar_historial
from llm import (
    ClienteLLM,
    ClienteLLMFake,
    ClienteLLMOpenAI,
    LLMNoDisponibleError,
    LLMRateLimitedError,
    armar_mensaje_usuario,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# Evita que clientes HTTP o SSE registren URLs o payloads internos en nivel INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("mcp").setLevel(logging.WARNING)

logger = logging.getLogger("agente")

_PROMPT_PATH = Path(__file__).parent / "prompts" / "agente_soporte.md"
_PROMPT_HISTORIAL_PATH = Path(__file__).parent / "prompts" / "historial.md"
_PROMPT_REESCRITURA_PATH = Path(__file__).parent / "prompts" / "reescribir_pregunta.md"
_MAX_LOG_FIELD_LEN = 120
MAX_HISTORIAL_ENTRADA = 200
MAX_MENSAJE_HISTORIAL_CHARS = 8000

RESPUESTA_SIN_EVIDENCIA = (
    "No encontramos información suficiente en la documentación para responder esta consulta."
)
MENSAJE_PREGUNTA_VACIA = "La pregunta no puede estar vacía."
MENSAJE_MENSAJE_VACIO = "El mensaje no puede estar vacío."
MENSAJE_FRAGMENTOS_NO_DISPONIBLES = (
    "No se pudieron obtener los fragmentos de documentación."
)
MENSAJE_LLM_CUOTA = (
    "El proveedor de lenguaje rechazó la solicitud por límite de cuota. Intentá de nuevo más tarde."
)
MENSAJE_LLM_NO_DISPONIBLE = "No se pudo obtener respuesta del proveedor de lenguaje."


def cargar_prompt(ruta: Path) -> str:
    """Lee un archivo de prompt desde disco y verifica que tenga contenido."""
    texto = ruta.read_text(encoding="utf-8").strip()
    if not texto:
        raise RuntimeError(f"El archivo de prompt está vacío: {ruta}")
    return texto


def cargar_prompt_soporte(ruta: Path = _PROMPT_PATH) -> str:
    """Lee el prompt del sistema desde disco y verifica que tenga contenido."""
    return cargar_prompt(ruta)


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


class MensajeHistorial(BaseModel):
    """Mensaje previo de la conversación (`user` o `assistant`)."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: StrictStr = Field(max_length=MAX_MENSAJE_HISTORIAL_CHARS)


class ResponderRequest(BaseModel):
    """Cuerpo de `POST /responder`."""

    model_config = ConfigDict(extra="forbid")

    question: StrictStr
    evidenceIds: list[Any]
    history: list[MensajeHistorial] = Field(
        default_factory=list, max_length=MAX_HISTORIAL_ENTRADA
    )


class ReescribirRequest(BaseModel):
    """Cuerpo de `POST /reescribir`."""

    model_config = ConfigDict(extra="forbid")

    message: StrictStr
    history: list[MensajeHistorial] = Field(
        default_factory=list, max_length=MAX_HISTORIAL_ENTRADA
    )


class ReescribirResponse(BaseModel):
    """Respuesta `200 OK` de `POST /reescribir`."""

    question: str


class CitaResponse(BaseModel):
    """Cita devuelta en `citations` de `POST /responder`."""

    n: int
    chunkId: UUID
    filename: str
    source: str
    repo: str | None
    path: str | None
    page: int | None


class ResponderResponse(BaseModel):
    """Respuesta `200 OK` de `POST /responder`."""

    answer: str
    sufficientEvidence: bool
    citations: list[CitaResponse]
    inventedCitations: list[int]
    fragmentsRequested: int
    fragmentsRead: int
    model: str | None
    durationMs: int


def _construir_lector_por_defecto() -> LectorFragmentos:
    if settings.fragmentos_backend == "fake":
        return LectorFragmentosFake()
    return LectorFragmentosMCP(
        mcp_url=settings.mcp_url,
        timeout_segundos=settings.mcp_timeout_segundos,
    )


def _construir_llm_por_defecto() -> ClienteLLM:
    if settings.llm_provider == "fake":
        return ClienteLLMFake(modelo=settings.llm_model or "fake")
    return ClienteLLMOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key.get_secret_value(),
        modelo=settings.llm_model,
        temperatura=settings.llm_temperatura,
        timeout_segundos=settings.llm_timeout_segundos,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Carga los prompts e inicializa los backends configurados al arrancar."""
    _app.state.prompt_soporte = cargar_prompt_soporte()
    _app.state.prompt_historial = cargar_prompt(_PROMPT_HISTORIAL_PATH)
    _app.state.prompt_reescritura = cargar_prompt(_PROMPT_REESCRITURA_PATH)
    _app.state.lector_fragmentos = _construir_lector_por_defecto()
    _app.state.cliente_llm = _construir_llm_por_defecto()
    yield


app = FastAPI(title="Support RAG Agente", lifespan=lifespan)

app.add_exception_handler(ApiError, api_error_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)


def obtener_prompt_soporte(request: Request) -> str:
    """Obtiene el prompt cargado al inicio (o lo carga bajo demanda si no corrió lifespan)."""
    prompt = getattr(request.app.state, "prompt_soporte", None)
    if prompt is None:
        prompt = cargar_prompt_soporte()
        request.app.state.prompt_soporte = prompt
    return prompt


def obtener_prompt_historial(request: Request) -> str:
    """Obtiene el anexo de historial cargado al inicio (o bajo demanda)."""
    prompt = getattr(request.app.state, "prompt_historial", None)
    if prompt is None:
        prompt = cargar_prompt(_PROMPT_HISTORIAL_PATH)
        request.app.state.prompt_historial = prompt
    return prompt


def obtener_prompt_reescritura(request: Request) -> str:
    """Obtiene el prompt de reescritura cargado al inicio (o bajo demanda)."""
    prompt = getattr(request.app.state, "prompt_reescritura", None)
    if prompt is None:
        prompt = cargar_prompt(_PROMPT_REESCRITURA_PATH)
        request.app.state.prompt_reescritura = prompt
    return prompt


def obtener_lector_fragmentos(request: Request) -> LectorFragmentos:
    """Dependencia inyectable para el lector de fragmentos."""
    lector = getattr(request.app.state, "lector_fragmentos", None)
    if lector is None:
        lector = _construir_lector_por_defecto()
        request.app.state.lector_fragmentos = lector
    return lector


def obtener_cliente_llm(request: Request) -> ClienteLLM:
    """Dependencia inyectable para el cliente del modelo de lenguaje."""
    cliente = getattr(request.app.state, "cliente_llm", None)
    if cliente is None:
        cliente = _construir_llm_por_defecto()
        request.app.state.cliente_llm = cliente
    return cliente


def _parsear_uuid_estricto(valor: Any) -> UUID | None:
    """Convierte un string UUID estándar en `UUID`; devuelve `None` si es inválido."""
    if not isinstance(valor, str):
        return None
    texto = valor.strip()
    if texto != valor or texto.startswith(("urn:", "{")):
        return None
    try:
        return UUID(texto)
    except ValueError:
        return None


def _validar_y_deduplicar_ids(raw_ids: list[Any], max_ids: int) -> list[UUID]:
    """Valida que cada ID sea UUID válido, deduplica preservando orden y aplica el tope."""
    ids_unicos: list[UUID] = []
    vistos: set[UUID] = set()
    invalidos = 0

    for item in raw_ids:
        uid = _parsear_uuid_estricto(item)
        if uid is None:
            invalidos += 1
            continue
        if uid not in vistos:
            vistos.add(uid)
            ids_unicos.append(uid)

    if invalidos > 0:
        if invalidos == 1:
            mensaje = "Se recibió 1 ID de evidencia con formato UUID inválido."
        else:
            mensaje = f"Se recibieron {invalidos} IDs de evidencia con formato UUID inválido."
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.INVALID_EVIDENCE_IDS,
            mensaje,
        )

    if len(ids_unicos) > max_ids:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.TOO_MANY_EVIDENCE_IDS,
            f"Se enviaron más de {max_ids} IDs de evidencia.",
        )

    return ids_unicos


@app.get("/health")
def health() -> dict[str, str]:
    """Verifica disponibilidad del servicio sin autenticación ni llamadas externas."""
    return {"status": "ok"}


@app.post("/responder", response_model=ResponderResponse)
async def responder(
    cuerpo: ResponderRequest,
    cliente_id: str = Depends(cliente_id_actual),
    lector: LectorFragmentos = Depends(obtener_lector_fragmentos),
    cliente_llm: ClienteLLM = Depends(obtener_cliente_llm),
    prompt_soporte: str = Depends(obtener_prompt_soporte),
    prompt_historial: str = Depends(obtener_prompt_historial),
) -> ResponderResponse:
    """Lee los fragmentos de evidencia del cliente vía MCP y genera una respuesta con citas."""
    inicio = time.perf_counter()
    cliente_log = _sanitizar_valor_log(cliente_id)

    pregunta = cuerpo.question.strip()
    if not pregunta:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.BAD_REQUEST,
            MENSAJE_PREGUNTA_VACIA,
        )
    if len(pregunta) > settings.max_query_chars:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.QUERY_TOO_LONG,
            f"La pregunta supera el máximo de {settings.max_query_chars} caracteres.",
        )

    ids_unicos = _validar_y_deduplicar_ids(cuerpo.evidenceIds, settings.agente_max_ids)
    ids_pedidos = len(ids_unicos)

    if ids_pedidos == 0:
        fragmentos = []
    else:
        try:
            fragmentos = await lector.leer(ids_unicos, cliente_id)
        except TokenInvalidoError as exc:
            raise ApiError(
                status.HTTP_401_UNAUTHORIZED,
                ErrorCode.TOKEN_INVALID,
                str(exc),
                headers=WWW_AUTHENTICATE_BEARER,
            ) from None
        except FragmentosNoDisponiblesError as exc:
            logger.error(
                "Agente error cliente=%s codigo=502 error=%s excepcion=%s",
                cliente_log,
                ErrorCode.FRAGMENTS_UNAVAILABLE.value,
                exc.tipo_causa,
            )
            raise ApiError(
                status.HTTP_502_BAD_GATEWAY,
                ErrorCode.FRAGMENTS_UNAVAILABLE,
                MENSAJE_FRAGMENTOS_NO_DISPONIBLES,
            ) from None

    if not fragmentos:
        duracion_ms = round((time.perf_counter() - inicio) * 1000)
        logger.info(
            "Agente responder cliente=%s ids_pedidos=%d fragmentos_leidos=0 "
            "citas=0 citas_inventadas=0 modelo=- llamo_llm=false duracion_ms=%d",
            cliente_log,
            ids_pedidos,
            duracion_ms,
        )
        return ResponderResponse(
            answer=RESPUESTA_SIN_EVIDENCIA,
            sufficientEvidence=False,
            citations=[],
            inventedCitations=[],
            fragmentsRequested=ids_pedidos,
            fragmentsRead=0,
            model=None,
            durationMs=duracion_ms,
        )

    historial_limpio = limpiar_historial(
        [{"role": item.role, "content": item.content} for item in cuerpo.history]
    )
    prompt_sistema = (
        f"{prompt_soporte}\n\n{prompt_historial}"
        if historial_limpio
        else prompt_soporte
    )
    mensaje_usuario = armar_mensaje_usuario(pregunta, fragmentos)
    try:
        if historial_limpio:
            respuesta_llm = await cliente_llm.generar(
                prompt_sistema, mensaje_usuario, historial=historial_limpio
            )
        else:
            respuesta_llm = await cliente_llm.generar(prompt_sistema, mensaje_usuario)
    except LLMRateLimitedError as exc:
        logger.warning(
            "Agente error cliente=%s codigo=503 error=%s excepcion=%s",
            cliente_log,
            ErrorCode.LLM_RATE_LIMITED.value,
            exc.tipo_causa,
        )
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            ErrorCode.LLM_RATE_LIMITED,
            MENSAJE_LLM_CUOTA,
        ) from None
    except LLMNoDisponibleError as exc:
        logger.error(
            "Agente error cliente=%s codigo=502 error=%s excepcion=%s",
            cliente_log,
            ErrorCode.LLM_UNAVAILABLE.value,
            exc.tipo_causa,
        )
        raise ApiError(
            status.HTTP_502_BAD_GATEWAY,
            ErrorCode.LLM_UNAVAILABLE,
            MENSAJE_LLM_NO_DISPONIBLE,
        ) from None

    resultado_citas = extraer_citas(respuesta_llm.texto, fragmentos)
    citas_respuesta = [
        CitaResponse(
            n=cita.n,
            chunkId=cita.chunk_id,
            filename=cita.filename,
            source=cita.source,
            repo=cita.repo,
            path=cita.path,
            page=cita.page,
        )
        for cita in resultado_citas.citas
    ]

    duracion_ms = round((time.perf_counter() - inicio) * 1000)
    logger.info(
        "Agente responder cliente=%s ids_pedidos=%d fragmentos_leidos=%d "
        "citas=%d citas_inventadas=%d modelo=%s llamo_llm=true duracion_ms=%d",
        cliente_log,
        ids_pedidos,
        len(fragmentos),
        len(citas_respuesta),
        len(resultado_citas.inventadas),
        _sanitizar_valor_log(respuesta_llm.modelo),
        duracion_ms,
    )

    return ResponderResponse(
        answer=respuesta_llm.texto,
        sufficientEvidence=True,
        citations=citas_respuesta,
        inventedCitations=resultado_citas.inventadas,
        fragmentsRequested=ids_pedidos,
        fragmentsRead=len(fragmentos),
        model=respuesta_llm.modelo,
        durationMs=duracion_ms,
    )


@app.post("/reescribir", response_model=ReescribirResponse)
async def reescribir(
    cuerpo: ReescribirRequest,
    cliente_id: str = Depends(cliente_id_actual),
    cliente_llm: ClienteLLM = Depends(obtener_cliente_llm),
    prompt_reescritura: str = Depends(obtener_prompt_reescritura),
) -> ReescribirResponse:
    """Reescribe el último mensaje con el historial para mejorar la búsqueda documental."""
    inicio = time.perf_counter()
    cliente_log = _sanitizar_valor_log(cliente_id)

    mensaje = cuerpo.message.strip()
    if not mensaje:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.BAD_REQUEST,
            MENSAJE_MENSAJE_VACIO,
        )
    if len(mensaje) > settings.max_query_chars:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.QUERY_TOO_LONG,
            f"El mensaje supera el máximo de {settings.max_query_chars} caracteres.",
        )

    historial_limpio = limpiar_historial(
        [{"role": item.role, "content": item.content} for item in cuerpo.history]
    )
    if not historial_limpio:
        duracion_ms = round((time.perf_counter() - inicio) * 1000)
        logger.info(
            "Agente reescribir cliente=%s historial=0 llamo_llm=false modelo=- duracion_ms=%d",
            cliente_log,
            duracion_ms,
        )
        return ReescribirResponse(question=mensaje)

    mensaje_usuario = armar_mensaje_reescritura(mensaje, historial_limpio)
    try:
        respuesta_llm = await cliente_llm.generar(prompt_reescritura, mensaje_usuario)
    except LLMRateLimitedError as exc:
        logger.warning(
            "Agente error cliente=%s codigo=503 error=%s excepcion=%s",
            cliente_log,
            ErrorCode.LLM_RATE_LIMITED.value,
            exc.tipo_causa,
        )
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            ErrorCode.LLM_RATE_LIMITED,
            MENSAJE_LLM_CUOTA,
        ) from None
    except LLMNoDisponibleError as exc:
        logger.error(
            "Agente error cliente=%s codigo=502 error=%s excepcion=%s",
            cliente_log,
            ErrorCode.LLM_UNAVAILABLE.value,
            exc.tipo_causa,
        )
        raise ApiError(
            status.HTTP_502_BAD_GATEWAY,
            ErrorCode.LLM_UNAVAILABLE,
            MENSAJE_LLM_NO_DISPONIBLE,
        ) from None

    pregunta_reescrita = " ".join(respuesta_llm.texto.splitlines()).strip()
    duracion_ms = round((time.perf_counter() - inicio) * 1000)
    logger.info(
        "Agente reescribir cliente=%s historial=%d llamo_llm=true modelo=%s duracion_ms=%d",
        cliente_log,
        len(historial_limpio),
        _sanitizar_valor_log(respuesta_llm.modelo),
        duracion_ms,
    )
    return ReescribirResponse(question=pregunta_reescrita)
