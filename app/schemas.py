from datetime import datetime
from typing import Literal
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
    repo: str | None
    path: str | None
    commitSha: str | None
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


class RepoSyncRequest(BaseModel):
    """Body JSON de POST /api/repos/sync."""

    model_config = ConfigDict(extra="forbid")

    repo: StrictStr

    @field_validator("repo")
    @classmethod
    def validar_repo_no_vacio(cls, valor: str) -> str:
        limpio = valor.strip()
        if not limpio:
            raise ValueError("El repositorio no puede estar vacío.")
        return limpio


class ErrorArchivoSync(BaseModel):
    """Detalle de un error puntual por archivo durante una sincronización."""

    path: str
    motivo: str


class RepoSyncResponse(BaseModel):
    """Respuesta de POST /api/repos/sync."""

    repo: str
    branch: str
    folder: str | None
    commitSha: str
    mode: Literal["sin_cambios", "compare", "completo"]
    nuevos: int
    actualizados: int
    sinCambios: int
    borrados: int
    erroresCount: int
    errores: list[ErrorArchivoSync]
