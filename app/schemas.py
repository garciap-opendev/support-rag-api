from uuid import UUID

from pydantic import BaseModel


class DocumentIngestionResponse(BaseModel):
    """Response payload for PDF document ingestion."""

    documentId: UUID
    chunksCount: int
    alreadyIndexed: bool
    message: str
