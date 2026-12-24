"""Endpoint conversacional `POST /api/chat` con historial, reescritura, búsqueda y citas."""

import logging
import time
import unicodedata

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
import httpx
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.api.cliente_actual import cliente_id_actual
from app.api.consulta import buscar_y_seleccionar_evidencia
from app.api.respuesta import (
    MENSAJE_AGENTE_NO_DISPONIBLE,
    MENSAJE_AGENTE_RESPUESTA_INVALIDA,
    MENSAJE_AGENTE_TIMEOUT,
    _es_error_agente_valido,
    _sanitizar_valor_log,
)
from app.config import settings
from app.database import get_db
from app.errors import ApiError, ErrorCode
from app.schemas import ChatRequest, ChatResponse, ResponderResponse

logger = logging.getLogger(__name__)

CHAT_SEARCH_K = 20

MENSAJE_CHAT_VACIO = "El mensaje no puede estar vacío."
MENSAJE_SIN_EVIDENCIA = (
    "No encontramos información suficiente en la documentación para responder esta consulta."
)
RESPUESTA_SALUDO = "Hola. ¿En qué puedo ayudarle con la documentación?"
RESPUESTA_AGRADECIMIENTO = (
    "De nada. Si tiene otra consulta sobre la documentación, con gusto le ayudo."
)
RESPUESTA_DESPEDIDA = (
    "Hasta luego. Quedo a su disposición si necesita otra consulta."
)

_SALUDOS = frozenset(
    {
        "hola",
        "buen dia",
        "buenos dias",
        "buenas",
        "buenas tardes",
        "buenas noches",
        "que tal",
        "como estas",
        "como esta",
        "hola buen dia",
        "hola buenos dias",
        "hola buenas tardes",
        "hola buenas noches",
        "hola que tal",
        "hola como estas",
        "hola como esta",
    }
)
_AGRADECIMIENTOS = frozenset(
    {
        "gracias",
        "muchas gracias",
        "mil gracias",
        "te agradezco",
        "le agradezco",
        "ok gracias",
        "dale gracias",
        "perfecto gracias",
        "genial gracias",
    }
)
_DESPEDIDAS = frozenset(
    {
        "chau",
        "chao",
        "adios",
        "hasta luego",
        "hasta pronto",
        "nos vemos",
        "buen fin de semana",
        "gracias chau",
        "gracias adios",
        "muchas gracias chau",
        "muchas gracias adios",
    }
)

router = APIRouter(prefix="/api", tags=["chat"])


def crear_cliente_agente_sync() -> httpx.Client:
    """Crea el cliente HTTP síncrono hacia el servicio agente (sin reintentos ni redirects)."""
    return httpx.Client(
        timeout=settings.agente_timeout_segundos,
        follow_redirects=False,
    )


def _normalizar_para_cortesia(texto: str) -> str:
    """Normaliza a minúsculas sin tildes ni signos para detectar saludos o despedidas breves."""
    sin_tildes = "".join(
        ch
        for ch in unicodedata.normalize("NFD", texto.lower())
        if unicodedata.category(ch) != "Mn"
    )
    solo_alfanum = "".join(ch if ch.isalnum() else " " for ch in sin_tildes)
    return " ".join(solo_alfanum.split())


def _respuesta_cortesia(mensaje: str) -> str | None:
    """Devuelve una respuesta fija de cortesía si el mensaje completo es solo saludo, agradecimiento o despedida."""
    normalizado = _normalizar_para_cortesia(mensaje)
    if not normalizado:
        return None
    if normalizado in _SALUDOS:
        return RESPUESTA_SALUDO
    if normalizado in _AGRADECIMIENTOS:
        return RESPUESTA_AGRADECIMIENTO
    if normalizado in _DESPEDIDAS:
        return RESPUESTA_DESPEDIDA
    return None


def _log_chat(
    *,
    cliente_id: str,
    mensajes: int,
    reescrita: bool,
    evidencia: int,
    codigo: int,
    duracion_ms: float,
) -> None:
    """Emite una línea de log por pedido a `POST /api/chat` sin contenido sensible."""
    nivel = logging.WARNING if codigo >= 400 else logging.INFO
    logger.log(
        nivel,
        "Chat POST /api/chat clienteId=%s mensajes=%d reescrita=%s "
        "evidencia=%d codigo=%d duracion_ms=%.2f",
        cliente_id,
        mensajes,
        "true" if reescrita else "false",
        evidencia,
        codigo,
        duracion_ms,
    )


def _reescribir_pregunta(
    *,
    mensaje: str,
    historial: list[dict[str, str]],
    headers_reenvio: dict[str, str],
    cliente_log: str,
) -> tuple[str, bool]:
    """Llama a `POST {AGENTE_URL}/reescribir`; ante cualquier fallo devuelve el mensaje original."""
    url_destino = f"{settings.agente_url.rstrip('/')}/reescribir"
    try:
        with crear_cliente_agente_sync() as cliente_http:
            respuesta = cliente_http.post(
                url_destino,
                json={"message": mensaje, "history": historial},
                headers=headers_reenvio,
            )
    except httpx.TimeoutException:
        logger.warning(
            "Chat reescritura fallida; se usa mensaje original clienteId=%s motivo=timeout",
            cliente_log,
        )
        return mensaje, False
    except httpx.HTTPError:
        logger.warning(
            "Chat reescritura fallida; se usa mensaje original clienteId=%s motivo=http_error",
            cliente_log,
        )
        return mensaje, False

    if respuesta.status_code != status.HTTP_200_OK:
        logger.warning(
            "Chat reescritura fallida; se usa mensaje original clienteId=%s motivo=http_%d",
            cliente_log,
            respuesta.status_code,
        )
        return mensaje, False

    try:
        payload = respuesta.json()
    except ValueError:
        logger.warning(
            "Chat reescritura fallida; se usa mensaje original clienteId=%s motivo=json_invalido",
            cliente_log,
        )
        return mensaje, False

    pregunta_raw = payload.get("question") if isinstance(payload, dict) else None
    if not isinstance(pregunta_raw, str):
        logger.warning(
            "Chat reescritura fallida; se usa mensaje original clienteId=%s motivo=respuesta_invalida",
            cliente_log,
        )
        return mensaje, False

    pregunta = pregunta_raw.strip()
    if not pregunta:
        logger.warning(
            "Chat reescritura fallida; se usa mensaje original clienteId=%s motivo=vacia",
            cliente_log,
        )
        return mensaje, False

    if len(pregunta) > settings.max_query_chars:
        logger.warning(
            "Chat reescritura fallida; se usa mensaje original clienteId=%s motivo=demasiado_larga",
            cliente_log,
        )
        return mensaje, False

    return pregunta, pregunta != mensaje


def _error_respuesta_invalida(
    *,
    cliente_log: str,
    mensajes: int,
    reescrita: bool,
    evidencia: int,
    inicio: float,
) -> ApiError:
    duracion_ms = (time.perf_counter() - inicio) * 1000
    _log_chat(
        cliente_id=cliente_log,
        mensajes=mensajes,
        reescrita=reescrita,
        evidencia=evidencia,
        codigo=status.HTTP_502_BAD_GATEWAY,
        duracion_ms=duracion_ms,
    )
    return ApiError(
        status.HTTP_502_BAD_GATEWAY,
        ErrorCode.AGENT_INVALID_RESPONSE,
        MENSAJE_AGENTE_RESPUESTA_INVALIDA,
    )


@router.post("/chat", response_model=ChatResponse)
def chat(
    cuerpo: ChatRequest,
    request: Request,
    cliente_id: str = Depends(cliente_id_actual),
    db: Session = Depends(get_db),
) -> ChatResponse | JSONResponse:
    """Reescribe si hay historial, busca evidencia y devuelve la respuesta con citas."""
    inicio = time.perf_counter()
    cliente_log = _sanitizar_valor_log(cliente_id)
    mensaje = cuerpo.message.strip()
    cantidad_mensajes = len(cuerpo.history) + 1

    if not mensaje:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_chat(
            cliente_id=cliente_log,
            mensajes=cantidad_mensajes,
            reescrita=False,
            evidencia=0,
            codigo=status.HTTP_400_BAD_REQUEST,
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.BAD_REQUEST,
            MENSAJE_CHAT_VACIO,
        )

    if len(mensaje) > settings.max_query_chars:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_chat(
            cliente_id=cliente_log,
            mensajes=cantidad_mensajes,
            reescrita=False,
            evidencia=0,
            codigo=status.HTTP_400_BAD_REQUEST,
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.QUERY_TOO_LONG,
            f"El mensaje supera el máximo de {settings.max_query_chars} caracteres.",
        )

    cortesia = _respuesta_cortesia(mensaje)
    if cortesia is not None:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_chat(
            cliente_id=cliente_log,
            mensajes=cantidad_mensajes,
            reescrita=False,
            evidencia=0,
            codigo=status.HTTP_200_OK,
            duracion_ms=duracion_ms,
        )
        return ChatResponse(
            answer=cortesia,
            citations=[],
            sufficientEvidence=False,
            searchQuestion=None,
        )

    headers_reenvio: dict[str, str] = {}
    authorization = request.headers.get("authorization")
    if authorization is not None:
        headers_reenvio["Authorization"] = authorization

    historial_payload = [
        {"role": item.role, "content": item.content} for item in cuerpo.history
    ]

    if historial_payload:
        pregunta_busqueda, reescrita = _reescribir_pregunta(
            mensaje=mensaje,
            historial=historial_payload,
            headers_reenvio=headers_reenvio,
            cliente_log=cliente_log,
        )
    else:
        pregunta_busqueda = mensaje
        reescrita = False

    busqueda = buscar_y_seleccionar_evidencia(
        db, cliente_id, pregunta_busqueda, k=CHAT_SEARCH_K
    )
    evidence_ids = [str(item.chunk_id) for item in busqueda.evidencia]

    if not busqueda.decision.suficiente or not evidence_ids:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_chat(
            cliente_id=cliente_log,
            mensajes=cantidad_mensajes,
            reescrita=reescrita,
            evidencia=0,
            codigo=status.HTTP_200_OK,
            duracion_ms=duracion_ms,
        )
        return ChatResponse(
            answer=MENSAJE_SIN_EVIDENCIA,
            citations=[],
            sufficientEvidence=False,
            searchQuestion=pregunta_busqueda,
        )

    cantidad_evidencia = len(evidence_ids)
    url_responder = f"{settings.agente_url.rstrip('/')}/responder"
    body_responder = {
        "question": mensaje,
        "evidenceIds": evidence_ids,
        "history": historial_payload,
    }

    try:
        with crear_cliente_agente_sync() as cliente_http:
            respuesta_agente = cliente_http.post(
                url_responder,
                json=body_responder,
                headers=headers_reenvio,
            )
    except httpx.TimeoutException:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_chat(
            cliente_id=cliente_log,
            mensajes=cantidad_mensajes,
            reescrita=reescrita,
            evidencia=cantidad_evidencia,
            codigo=status.HTTP_504_GATEWAY_TIMEOUT,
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
            mensajes=cantidad_mensajes,
            reescrita=reescrita,
            evidencia=cantidad_evidencia,
            inicio=inicio,
        ) from None
    except httpx.HTTPError:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_chat(
            cliente_id=cliente_log,
            mensajes=cantidad_mensajes,
            reescrita=reescrita,
            evidencia=cantidad_evidencia,
            codigo=status.HTTP_503_SERVICE_UNAVAILABLE,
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
            mensajes=cantidad_mensajes,
            reescrita=reescrita,
            evidencia=cantidad_evidencia,
            inicio=inicio,
        ) from None

    if respuesta_agente.status_code == status.HTTP_200_OK:
        if not isinstance(payload, dict):
            raise _error_respuesta_invalida(
                cliente_log=cliente_log,
                mensajes=cantidad_mensajes,
                reescrita=reescrita,
                evidencia=cantidad_evidencia,
                inicio=inicio,
            )
        try:
            respuesta_valida = ResponderResponse.model_validate(payload)
        except ValidationError:
            raise _error_respuesta_invalida(
                cliente_log=cliente_log,
                mensajes=cantidad_mensajes,
                reescrita=reescrita,
                evidencia=cantidad_evidencia,
                inicio=inicio,
            ) from None

        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_chat(
            cliente_id=cliente_log,
            mensajes=cantidad_mensajes,
            reescrita=reescrita,
            evidencia=cantidad_evidencia,
            codigo=status.HTTP_200_OK,
            duracion_ms=duracion_ms,
        )
        return ChatResponse(
            answer=respuesta_valida.answer,
            citations=respuesta_valida.citations,
            sufficientEvidence=respuesta_valida.sufficientEvidence,
            searchQuestion=pregunta_busqueda,
        )

    if respuesta_agente.status_code >= 400 and _es_error_agente_valido(payload):
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_chat(
            cliente_id=cliente_log,
            mensajes=cantidad_mensajes,
            reescrita=reescrita,
            evidencia=cantidad_evidencia,
            codigo=respuesta_agente.status_code,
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
        mensajes=cantidad_mensajes,
        reescrita=reescrita,
        evidencia=cantidad_evidencia,
        inicio=inicio,
    )
