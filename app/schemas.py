from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class DocumentIngestionResponse(BaseModel):
    """Response payload for PDF document ingestion."""

    documentId: UUID
    chunksCount: int
    alreadyIndexed: bool
    message: str
    # Solo cuando `alreadyIndexed` es true: indica usar PUT para actualizar el documento.
    warning: str | None = None


class DocumentUpdateResponse(BaseModel):
    """Respuesta de PUT /api/documents/{document_id}."""

    documentId: UUID
    chunksCount: int
    updated: bool
    message: str


class DocumentoResumen(BaseModel):
    """Documento en el listado de GET /api/documents (sin texto completo ni embeddings)."""

    id: UUID
    filename: str
    fileHash: str
    source: str
    chunksCount: int
    createdAt: datetime
