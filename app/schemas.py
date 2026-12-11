from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator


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


class ConsultaRequest(BaseModel):
    """Body JSON de POST /api/query."""

    model_config = ConfigDict(extra="forbid")

    question: StrictStr
    k: StrictInt = Field(default=5, ge=1, le=20)

    @field_validator("question")
    @classmethod
    def validar_pregunta_no_vacia(cls, valor: str) -> str:
        limpia = valor.strip()
        if not limpia:
            raise ValueError("La pregunta no puede estar vacía.")
        return limpia


class ResultadoConsulta(BaseModel):
    """Fragmento recuperado en POST /api/query."""

    content: str
    score: float
    documentId: UUID
    filename: str
    source: str
    repo: str | None
    path: str | None
    page: int | None
    chunkIndex: int


class ConsultaResponse(BaseModel):
    """Respuesta de POST /api/query."""

    question: str
    k: int
    sufficientEvidence: bool
    bestScore: float | None
    threshold: float | None
    reason: str
    message: str
    resultsCount: int
    results: list[ResultadoConsulta]


class RepoResumen(BaseModel):
    """Repositorio configurado para el cliente en GET /api/repos."""

    repo: str
    branch: str
    folder: str | None
    active: bool
    documentsCount: int
    lastCommitSha: str | None
    lastSyncAt: datetime | None
