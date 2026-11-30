import logging

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.errors import MENSAJE_ERROR_INTERNO, ApiError, ErrorCode
from app.schemas import DocumentIngestionResponse
from app.services.ingestion import IngestionError, ingest_pdf_document
from app.services.pdf_extractor import InvalidPDFError, PDFWithoutTextError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["documents"])


@router.post("/documents", response_model=DocumentIngestionResponse)
def upload_document(
    response: Response,
    clienteId: str | None = Form(default=None),
    file: UploadFile | None = File(default=None),
    db: Session = Depends(get_db),
) -> DocumentIngestionResponse:
    """Ingest a PDF document for a given client."""
    if clienteId is None or not clienteId.strip():
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.BAD_REQUEST,
            "El campo 'clienteId' es obligatorio y no puede estar vacío.",
        )

    if file is None or not file.filename or not file.filename.strip():
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.BAD_REQUEST,
            "Debe adjuntar un archivo PDF válido.",
        )

    file_bytes = file.file.read()
    if not file_bytes:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.EMPTY_FILE,
            "El archivo enviado está vacío.",
        )

    try:
        result = ingest_pdf_document(
            db=db,
            client_id=clienteId.strip(),
            filename=file.filename,
            file_bytes=file_bytes,
        )
    except InvalidPDFError as exc:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST, ErrorCode.INVALID_PDF, str(exc)
        ) from exc
    except PDFWithoutTextError as exc:
        raise ApiError(
            status.HTTP_400_BAD_REQUEST, ErrorCode.PDF_WITHOUT_TEXT, str(exc)
        ) from exc
    except IngestionError as exc:
        # El detalle (modelo, base, traceback) va al log, nunca al cliente.
        logger.exception("Falló la ingesta del documento '%s'", file.filename)
        raise ApiError(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            ErrorCode.INTERNAL_ERROR,
            MENSAJE_ERROR_INTERNO,
        ) from exc

    if result.already_indexed:
        response.status_code = status.HTTP_200_OK
        return DocumentIngestionResponse(
            documentId=result.document_id,
            chunksCount=result.chunks_count,
            alreadyIndexed=True,
            message="El documento ya estaba indexado para este cliente.",
        )

    response.status_code = status.HTTP_201_CREATED
    return DocumentIngestionResponse(
        documentId=result.document_id,
        chunksCount=result.chunks_count,
        alreadyIndexed=False,
        message="Documento indexado correctamente.",
    )
