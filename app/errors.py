"""Formato único de error de la API: `{"error": "CODIGO", "mensaje": "..."}`."""

from enum import StrEnum
import logging

from fastapi import Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class ErrorCode(StrEnum):
    """Códigos de error que puede devolver la API (único lugar donde se definen)."""

    BAD_REQUEST = "BAD_REQUEST"
    EMPTY_FILE = "EMPTY_FILE"
    INVALID_PDF = "INVALID_PDF"
    INVALID_MD = "INVALID_MD"
    UNSUPPORTED_FILE_TYPE = "UNSUPPORTED_FILE_TYPE"
    PDF_WITHOUT_TEXT = "PDF_WITHOUT_TEXT"
    UNKNOWN_CLIENT = "UNKNOWN_CLIENT"
    UNKNOWN_REPO = "UNKNOWN_REPO"
    TOKEN_MISSING = "TOKEN_MISSING"
    TOKEN_INVALID = "TOKEN_INVALID"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    LOGIN_INVALID = "LOGIN_INVALID"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    DOCUMENT_NOT_FOUND = "DOCUMENT_NOT_FOUND"
    REPO_NOT_FOUND = "REPO_NOT_FOUND"
    DUPLICATE_DOCUMENT = "DUPLICATE_DOCUMENT"
    SYNC_IN_PROGRESS = "SYNC_IN_PROGRESS"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    QUERY_TOO_LONG = "QUERY_TOO_LONG"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    GITHUB_UNAVAILABLE = "GITHUB_UNAVAILABLE"
    AGENT_UNAVAILABLE = "AGENT_UNAVAILABLE"
    AGENT_TIMEOUT = "AGENT_TIMEOUT"
    AGENT_INVALID_RESPONSE = "AGENT_INVALID_RESPONSE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


MENSAJE_ERROR_INTERNO = "Ocurrió un error interno. Intentá de nuevo más tarde."

# Status HTTP -> (código, mensaje por defecto) para las HTTPException de Starlette.
_HTTP_STATUS_A_ERROR: dict[int, tuple[ErrorCode, str]] = {
    status.HTTP_400_BAD_REQUEST: (ErrorCode.BAD_REQUEST, "La solicitud es inválida."),
    status.HTTP_401_UNAUTHORIZED: (ErrorCode.UNAUTHORIZED, "Se requiere autenticación."),
    status.HTTP_403_FORBIDDEN: (ErrorCode.FORBIDDEN, "No tenés permiso para este recurso."),
    status.HTTP_404_NOT_FOUND: (ErrorCode.NOT_FOUND, "El recurso solicitado no existe."),
    status.HTTP_405_METHOD_NOT_ALLOWED: (
        ErrorCode.METHOD_NOT_ALLOWED,
        "El método HTTP no está permitido para esta ruta.",
    ),
    413: (
        ErrorCode.FILE_TOO_LARGE,
        "El archivo supera el tamaño máximo permitido.",
    ),
    422: (
        ErrorCode.VALIDATION_ERROR,
        "Los datos enviados no son válidos.",
    ),
}


class ApiError(Exception):
    """Error de negocio que se devuelve al cliente con status, código y mensaje."""

    def __init__(
        self,
        status_code: int,
        error: ErrorCode,
        mensaje: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(mensaje)
        self.status_code = status_code
        self.error = error
        self.mensaje = mensaje
        self.headers = headers


def error_response(
    status_code: int,
    error: ErrorCode,
    mensaje: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Arma la respuesta JSON con el formato único de error."""
    return JSONResponse(
        status_code=status_code,
        content={"error": error.value, "mensaje": mensaje},
        headers=headers,
    )


async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    """ApiError -> su status con `{error, mensaje}`."""
    return error_response(exc.status_code, exc.error, exc.mensaje, headers=exc.headers)


async def http_exception_handler(
    _request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    """HTTPException de Starlette/FastAPI -> código según el status."""
    if exc.status_code >= 500:
        error, mensaje = ErrorCode.INTERNAL_ERROR, MENSAJE_ERROR_INTERNO
    else:
        error, mensaje = _HTTP_STATUS_A_ERROR.get(
            exc.status_code, (ErrorCode.BAD_REQUEST, "La solicitud es inválida.")
        )
    return error_response(exc.status_code, error, mensaje, headers=exc.headers)


_ORIGENES_REQUEST = {"body", "query", "path", "header", "cookie"}


def _describir_error_validacion(detalle: dict) -> str:
    """Traduce un error de validación de FastAPI a una frase en castellano."""
    ubicacion = [
        str(parte) for parte in detalle.get("loc", ()) if parte not in _ORIGENES_REQUEST
    ]
    campo = ".".join(ubicacion) or "cuerpo de la solicitud"
    if detalle.get("type") == "missing":
        return f"falta el campo obligatorio '{campo}'"
    return f"el campo '{campo}' tiene un valor inválido"


async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    """RequestValidationError (422) -> VALIDATION_ERROR indicando qué campo falló."""
    problemas = [_describir_error_validacion(detalle) for detalle in exc.errors()]
    if problemas:
        mensaje = "Datos inválidos: " + "; ".join(problemas) + "."
    else:
        mensaje = "Los datos enviados no son válidos."
    return error_response(
        422, ErrorCode.VALIDATION_ERROR, mensaje
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Exception no controlada (500): detalle al log, mensaje genérico al cliente."""
    logger.exception(
        "Error no controlado en %s %s", request.method, request.url.path, exc_info=exc
    )
    return error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        ErrorCode.INTERNAL_ERROR,
        MENSAJE_ERROR_INTERNO,
    )
