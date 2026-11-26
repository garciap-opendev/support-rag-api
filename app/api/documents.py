from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import DocumentIngestionResponse
from app.services.ingestion import IngestionError, ingest_pdf_document
from app.services.pdf_extractor import InvalidPDFError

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
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El campo 'clienteId' es obligatorio y no puede estar vacío.",
        )

    if file is None or not file.filename or not file.filename.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Debe adjuntar un archivo PDF válido.",
        )

    file_bytes = file.file.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El archivo enviado está vacío.",
        )

    try:
        result = ingest_pdf_document(
            db=db,
            client_id=clienteId.strip(),
            filename=file.filename,
            file_bytes=file_bytes,
        )
    except InvalidPDFError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except IngestionError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al procesar la ingesta del documento: {exc}",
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
