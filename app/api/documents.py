from collections.abc import Callable, Coroutine
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.api.cliente_actual import cliente_id_actual
from app.config import settings
from app.database import get_db
from app.errors import MENSAJE_ERROR_INTERNO, ApiError, ErrorCode
from app.schemas import DocumentIngestionResponse
from app.services.ingestion import (
    IngestionError,
    ingest_markdown_document,
    ingest_pdf_document,
)
from app.services.md_extractor import InvalidMDError, MDWithoutTextError
from app.services.pdf_extractor import InvalidPDFError, PDFWithoutTextError
from app.services.tipos_archivo import (
    TipoArchivo,
    TipoNoPermitidoError,
    detectar_tipo,
    validar_contenido,
)

logger = logging.getLogger(__name__)

TAMANO_BLOQUE = 1024 * 1024  # 1 MB
BYTES_POR_MB = 1024 * 1024
_MAX_LOG_FIELD_LEN = 120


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


def _log_ingesta(
    *,
    cliente_id: str,
    archivo: str,
    fragmentos: int,
    estado: str,
    codigo: int,
    duracion_ms: float,
) -> None:
    """Emite una línea de log consistente por cada respuesta de POST /api/documents."""
    if codigo >= 500:
        nivel = logging.ERROR
    elif codigo >= 400:
        nivel = logging.WARNING
    else:
        nivel = logging.INFO

    logger.log(
        nivel,
        "Ingesta POST /api/documents clienteId=%s archivo=%s fragmentos=%d estado=%s codigo=%d duracion_ms=%.2f",
        cliente_id,
        archivo,
        fragmentos,
        estado,
        codigo,
        duracion_ms,
    )


class _DocumentIngestionRoute(APIRoute):
    """Registra también errores (401/400/422/500) ocurridos antes de entrar al endpoint."""

    def get_route_handler(
        self,
    ) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            inicio = time.perf_counter()
            request.state.ingesta_logueada = False
            try:
                return await original_route_handler(request)
            except RequestValidationError:
                duracion_ms = (time.perf_counter() - inicio) * 1000
                _log_ingesta(
                    cliente_id="-",
                    archivo="-",
                    fragmentos=0,
                    estado="error",
                    codigo=422,
                    duracion_ms=duracion_ms,
                )
                raise
            except ApiError as exc:
                if not getattr(request.state, "ingesta_logueada", False):
                    duracion_ms = (time.perf_counter() - inicio) * 1000
                    _log_ingesta(
                        cliente_id="-",
                        archivo="-",
                        fragmentos=0,
                        estado="error",
                        codigo=exc.status_code,
                        duracion_ms=duracion_ms,
                    )
                raise
            except Exception:
                if not getattr(request.state, "ingesta_logueada", False):
                    duracion_ms = (time.perf_counter() - inicio) * 1000
                    _log_ingesta(
                        cliente_id="-",
                        archivo="-",
                        fragmentos=0,
                        estado="error",
                        codigo=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        duracion_ms=duracion_ms,
                    )
                raise

        return custom_route_handler


router = APIRouter(
    prefix="/api",
    tags=["documents"],
    route_class=_DocumentIngestionRoute,
)


def _leer_con_limite(file: UploadFile, max_mb: int) -> bytes:
    """Lee el archivo en bloques y corta con 413 apenas supera `max_mb` MB."""
    limite_bytes = max_mb * BYTES_POR_MB
    contenido = bytearray()
    while bloque := file.file.read(TAMANO_BLOQUE):
        contenido.extend(bloque)
        if len(contenido) > limite_bytes:
            raise ApiError(
                413,
                ErrorCode.FILE_TOO_LARGE,
                f"El archivo supera el tamaño máximo de {max_mb} MB.",
            )
    return bytes(contenido)


@router.post("/documents", response_model=DocumentIngestionResponse)
def upload_document(
    request: Request,
    response: Response,
    cliente_id: str = Depends(cliente_id_actual),
    file: UploadFile | None = File(default=None),
    db: Session = Depends(get_db),
) -> DocumentIngestionResponse:
    """Ingest a PDF or Markdown document for the authenticated client."""
    inicio = time.perf_counter()
    cliente_log = _sanitizar_valor_log(cliente_id)
    archivo_log = _sanitizar_valor_log(file.filename if file is not None else None)
    fragmentos = 0
    estado = "error"
    codigo_http = status.HTTP_500_INTERNAL_SERVER_ERROR

    try:
        if file is None or not file.filename or not file.filename.strip():
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                ErrorCode.BAD_REQUEST,
                "Debe adjuntar un archivo PDF válido.",
            )

        # Tipo por extensión: solo mira el nombre, así se rechaza antes de leer el archivo.
        try:
            tipo = detectar_tipo(file.filename)
        except TipoNoPermitidoError as exc:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST, ErrorCode.UNSUPPORTED_FILE_TYPE, str(exc)
            ) from exc

        file_bytes = _leer_con_limite(file, settings.max_upload_mb)
        if not file_bytes:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                ErrorCode.EMPTY_FILE,
                "El archivo enviado está vacío.",
            )

        try:
            # Confirma por contenido que el archivo es del tipo que dice su extensión.
            validar_contenido(tipo, file_bytes)
            ingestar = (
                ingest_markdown_document if tipo is TipoArchivo.MD else ingest_pdf_document
            )
            result = ingestar(
                db=db,
                client_id=cliente_id,
                filename=file.filename,
                file_bytes=file_bytes,
            )
        except InvalidPDFError as exc:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST, ErrorCode.INVALID_PDF, str(exc)
            ) from exc
        except InvalidMDError as exc:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST, ErrorCode.INVALID_MD, str(exc)
            ) from exc
        except MDWithoutTextError as exc:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST, ErrorCode.EMPTY_FILE, str(exc)
            ) from exc
        except PDFWithoutTextError as exc:
            raise ApiError(
                status.HTTP_400_BAD_REQUEST, ErrorCode.PDF_WITHOUT_TEXT, str(exc)
            ) from exc
        except IngestionError as exc:
            # El detalle (modelo, base, traceback) va al log, nunca al cliente.
            logger.exception("Falló la ingesta del documento '%s'", archivo_log)
            raise ApiError(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                ErrorCode.INTERNAL_ERROR,
                MENSAJE_ERROR_INTERNO,
            ) from exc

        fragmentos = result.chunks_count
        if result.already_indexed:
            codigo_http = status.HTTP_200_OK
            estado = "duplicado"
            response.status_code = codigo_http
            return DocumentIngestionResponse(
                documentId=result.document_id,
                chunksCount=result.chunks_count,
                alreadyIndexed=True,
                message="El documento ya estaba indexado para este cliente.",
            )

        codigo_http = status.HTTP_201_CREATED
        estado = "nuevo"
        response.status_code = codigo_http
        return DocumentIngestionResponse(
            documentId=result.document_id,
            chunksCount=result.chunks_count,
            alreadyIndexed=False,
            message="Documento indexado correctamente.",
        )
    except ApiError as exc:
        codigo_http = exc.status_code
        estado = "error"
        raise
    finally:
        request.state.ingesta_logueada = True
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_ingesta(
            cliente_id=cliente_log,
            archivo=archivo_log,
            fragmentos=fragmentos,
            estado=estado,
            codigo=codigo_http,
            duracion_ms=duracion_ms,
        )
