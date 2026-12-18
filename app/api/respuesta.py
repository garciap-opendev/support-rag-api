"""Endpoint proxy `POST /api/responder` que reenvía solicitudes al servicio agente."""

import logging
import time

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
import httpx
from pydantic import ValidationError

from app.api.cliente_actual import cliente_id_actual
from app.config import settings
from app.errors import ApiError, ErrorCode
from app.schemas import ResponderRequest, ResponderResponse

logger = logging.getLogger(__name__)

_MAX_LOG_FIELD_LEN = 120

MENSAJE_PREGUNTA_VACIA = "La pregunta no puede estar vacía."
MENSAJE_AGENTE_NO_DISPONIBLE = "El servicio de respuestas no está disponible."
MENSAJE_AGENTE_TIMEOUT = "El servicio de respuestas tardó demasiado en responder."
MENSAJE_AGENTE_RESPUESTA_INVALIDA = (
    "El servicio de respuestas devolvió una respuesta inválida."
)

router = APIRouter(prefix="/api", tags=["responder"])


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


def _log_respuesta(
    *,
    cliente_id: str,
    largo_pregunta: int,
    cantidad_ids: int,
    codigo: int,
    duracion_ms: float,
    error: str | None = None,
) -> None:
    """Emite una línea de log por pedido a `POST /api/responder` sin pregunta, token ni respuesta."""
    nivel = logging.WARNING if codigo >= 400 else logging.INFO
    error_texto = "-" if error is None else _sanitizar_valor_log(error)
    logger.log(
        nivel,
        "Respuesta POST /api/responder clienteId=%s largo_pregunta=%d evidence_ids=%d "
        "codigo=%d error=%s duracion_ms=%.2f",
        cliente_id,
        largo_pregunta,
        cantidad_ids,
        codigo,
        error_texto,
        duracion_ms,
    )


def crear_cliente_agente() -> httpx.AsyncClient:
    """Crea el cliente HTTP asíncrono hacia el servicio agente (sin reintentos ni redirects)."""
    return httpx.AsyncClient(
        timeout=settings.agente_timeout_segundos,
        follow_redirects=False,
    )


def _es_error_agente_valido(payload: object) -> bool:
    """Indica si el JSON recibido tiene exactamente el contrato de error `{error, mensaje}`."""
    return (
        isinstance(payload, dict)
        and set(payload.keys()) == {"error", "mensaje"}
        and isinstance(payload["error"], str)
        and bool(payload["error"].strip())
        and isinstance(payload["mensaje"], str)
        and bool(payload["mensaje"].strip())
    )


def _error_respuesta_invalida(
    *,
    cliente_log: str,
    largo_pregunta: int,
    cantidad_ids: int,
    inicio: float,
) -> ApiError:
    duracion_ms = (time.perf_counter() - inicio) * 1000
    _log_respuesta(
        cliente_id=cliente_log,
        largo_pregunta=largo_pregunta,
        cantidad_ids=cantidad_ids,
        codigo=status.HTTP_502_BAD_GATEWAY,
        error=ErrorCode.AGENT_INVALID_RESPONSE.value,
        duracion_ms=duracion_ms,
    )
    return ApiError(
        status.HTTP_502_BAD_GATEWAY,
        ErrorCode.AGENT_INVALID_RESPONSE,
        MENSAJE_AGENTE_RESPUESTA_INVALIDA,
    )


@router.post("/responder", response_model=ResponderResponse)
async def responder(
    cuerpo: ResponderRequest,
    request: Request,
    cliente_id: str = Depends(cliente_id_actual),
) -> JSONResponse:
    """Valida token y campos básicos y reenvía la solicitud a `POST {AGENTE_URL}/responder`."""
    inicio = time.perf_counter()
    cliente_log = _sanitizar_valor_log(cliente_id)
    pregunta = cuerpo.question.strip()
    largo_pregunta = len(pregunta)
    cantidad_ids = len(cuerpo.evidenceIds)

    if not pregunta:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_respuesta(
            cliente_id=cliente_log,
            largo_pregunta=largo_pregunta,
            cantidad_ids=cantidad_ids,
            codigo=status.HTTP_400_BAD_REQUEST,
            error=ErrorCode.BAD_REQUEST.value,
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.BAD_REQUEST,
            MENSAJE_PREGUNTA_VACIA,
        )

    if largo_pregunta > settings.max_query_chars:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_respuesta(
            cliente_id=cliente_log,
            largo_pregunta=largo_pregunta,
            cantidad_ids=cantidad_ids,
            codigo=status.HTTP_400_BAD_REQUEST,
            error=ErrorCode.QUERY_TOO_LONG.value,
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.QUERY_TOO_LONG,
            f"La pregunta supera el máximo de {settings.max_query_chars} caracteres.",
        )

    url_destino = f"{settings.agente_url.rstrip('/')}/responder"
    headers_reenvio: dict[str, str] = {}
    authorization = request.headers.get("authorization")
    if authorization is not None:
        headers_reenvio["Authorization"] = authorization

    body_reenvio = {
        "question": cuerpo.question,
        "evidenceIds": list(cuerpo.evidenceIds),
    }

    try:
        async with crear_cliente_agente() as cliente_http:
            respuesta_agente = await cliente_http.post(
                url_destino,
                json=body_reenvio,
                headers=headers_reenvio,
            )
    except httpx.TimeoutException:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_respuesta(
            cliente_id=cliente_log,
            largo_pregunta=largo_pregunta,
            cantidad_ids=cantidad_ids,
            codigo=status.HTTP_504_GATEWAY_TIMEOUT,
            error=ErrorCode.AGENT_TIMEOUT.value,
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_504_GATEWAY_TIMEOUT,
            ErrorCode.AGENT_TIMEOUT,
            MENSAJE_AGENTE_TIMEOUT,
        ) from None
    except httpx.DecodingError:
        raise _error_respuesta_invalida(
            cliente_log=cliente_log,
            largo_pregunta=largo_pregunta,
            cantidad_ids=cantidad_ids,
            inicio=inicio,
        ) from None
    except httpx.HTTPError:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_respuesta(
            cliente_id=cliente_log,
            largo_pregunta=largo_pregunta,
            cantidad_ids=cantidad_ids,
            codigo=status.HTTP_503_SERVICE_UNAVAILABLE,
            error=ErrorCode.AGENT_UNAVAILABLE.value,
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            ErrorCode.AGENT_UNAVAILABLE,
            MENSAJE_AGENTE_NO_DISPONIBLE,
        ) from None

    try:
        payload = respuesta_agente.json()
    except ValueError:
        raise _error_respuesta_invalida(
            cliente_log=cliente_log,
            largo_pregunta=largo_pregunta,
            cantidad_ids=cantidad_ids,
            inicio=inicio,
        ) from None

    if respuesta_agente.status_code == status.HTTP_200_OK:
        if not isinstance(payload, dict):
            raise _error_respuesta_invalida(
                cliente_log=cliente_log,
                largo_pregunta=largo_pregunta,
                cantidad_ids=cantidad_ids,
                inicio=inicio,
            )
        try:
            ResponderResponse.model_validate(payload)
        except ValidationError:
            raise _error_respuesta_invalida(
                cliente_log=cliente_log,
                largo_pregunta=largo_pregunta,
                cantidad_ids=cantidad_ids,
                inicio=inicio,
            ) from None

        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_respuesta(
            cliente_id=cliente_log,
            largo_pregunta=largo_pregunta,
            cantidad_ids=cantidad_ids,
            codigo=status.HTTP_200_OK,
            error=None,
            duracion_ms=duracion_ms,
        )
        return JSONResponse(status_code=status.HTTP_200_OK, content=payload)

    if respuesta_agente.status_code >= 400 and _es_error_agente_valido(payload):
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_respuesta(
            cliente_id=cliente_log,
            largo_pregunta=largo_pregunta,
            cantidad_ids=cantidad_ids,
            codigo=respuesta_agente.status_code,
            error=payload["error"],
            duracion_ms=duracion_ms,
        )
        headers_respuesta: dict[str, str] | None = None
        if respuesta_agente.status_code == status.HTTP_401_UNAUTHORIZED:
            www_auth = respuesta_agente.headers.get("www-authenticate")
            if www_auth:
                headers_respuesta = {"WWW-Authenticate": www_auth}
        return JSONResponse(
            status_code=respuesta_agente.status_code,
            content={"error": payload["error"], "mensaje": payload["mensaje"]},
            headers=headers_respuesta,
        )

    raise _error_respuesta_invalida(
        cliente_log=cliente_log,
        largo_pregunta=largo_pregunta,
        cantidad_ids=cantidad_ids,
        inicio=inicio,
    )
