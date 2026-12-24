"""GET y DELETE de documentos de un cliente (#22).

Router aparte del de ingesta: así sus 422 no se registran como "Ingesta POST" (#20).
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api.cliente_actual import cliente_id_actual
from app.database import get_db
from app.errors import ApiError, ErrorCode
from app.schemas import DocumentoResumen
from app.services.documentos import (
    DocumentoNoEncontradoError,
    borrar_documento,
    listar_documentos,
)

router = APIRouter(prefix="/api", tags=["documents"])


@router.get("/documents", response_model=list[DocumentoResumen])
def listar(
    cliente_id: str = Depends(cliente_id_actual),
    db: Session = Depends(get_db),
) -> list[DocumentoResumen]:
    """Lista los documentos del cliente, del más nuevo al más viejo."""
    return [
        DocumentoResumen(
            id=doc.id,
            filename=doc.filename,
            fileHash=doc.file_hash,
            source=doc.source,
            repo=doc.repo,
            path=doc.path,
            commitSha=doc.commit_sha,
            chunksCount=doc.chunks_count,
            createdAt=doc.created_at,
        )
        for doc in listar_documentos(db, cliente_id)
    ]


@router.delete(
    "/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def borrar(
    document_id: UUID,
    cliente_id: str = Depends(cliente_id_actual),
    db: Session = Depends(get_db),
) -> Response:
    """Borra un documento del cliente y sus chunks. 404 si no existe o es de otro cliente."""
    try:
        borrar_documento(db, cliente_id, document_id)
    except DocumentoNoEncontradoError as exc:
        raise ApiError(
            status.HTTP_404_NOT_FOUND, ErrorCode.DOCUMENT_NOT_FOUND, str(exc)
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
