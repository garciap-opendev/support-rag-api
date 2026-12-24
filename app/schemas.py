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


MAX_QUERY_REPOS = 10


class ConsultaRequest(BaseModel):
    """Body JSON de POST /api/query."""

    model_config = ConfigDict(extra="forbid")

    question: StrictStr
    k: StrictInt = Field(default=20, ge=1, le=20)
    repos: list[StrictStr] | None = None

    @field_validator("question")
    @classmethod
    def validar_pregunta_no_vacia(cls, valor: str) -> str:
        limpia = valor.strip()
        if not limpia:
            raise ValueError("La pregunta no puede estar vacía.")
        return limpia

    @field_validator("repos")
    @classmethod
    def validar_y_normalizar_repos(cls, valor: list[str] | None) -> list[str] | None:
        if valor is None:
            return None
        if not 1 <= len(valor) <= MAX_QUERY_REPOS:
            raise ValueError(
                f"La lista de repositorios debe tener entre 1 y {MAX_QUERY_REPOS} elementos."
            )
        normalizados: list[str] = []
        vistos: set[str] = set()
        for item in valor:
            limpio = item.strip()
            if not limpio:
                raise ValueError("Los nombres de repositorio no pueden estar vacíos.")
            clave = limpio.lower()
            if clave not in vistos:
                vistos.add(clave)
                normalizados.append(limpio)
        return normalizados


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
    chunkId: UUID


class ConsultaResponse(BaseModel):
    """Respuesta de POST /api/query."""

    question: str
    k: int
    repos: list[str] | None
    sufficientEvidence: bool
    bestScore: float | None
    threshold: float | None
    reason: str
    message: str
    resultsCount: int
    results: list[ResultadoConsulta]
    evidenceCount: int
    evidence: list[ResultadoConsulta]
    evidenceIds: list[UUID]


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


class ResponderRequest(BaseModel):
    """Body JSON de POST /api/responder."""

    model_config = ConfigDict(extra="forbid")

    question: StrictStr
    evidenceIds: list[StrictStr]


class CitaRespuesta(BaseModel):
    """Cita bibliográfica devuelta en `citations` de POST /api/responder."""

    n: int
    chunkId: UUID
    filename: str
    source: str
    repo: str | None
    path: str | None
    page: int | None


class ResponderResponse(BaseModel):
    """Respuesta 200 OK de POST /api/responder."""

    answer: str
    sufficientEvidence: bool
    citations: list[CitaRespuesta]
    inventedCitations: list[int]
    fragmentsRequested: int
    fragmentsRead: int
    model: str | None
    durationMs: int


class LoginRequest(BaseModel):
    """Body JSON de POST /api/login."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    usuario: StrictStr = Field(min_length=1, max_length=100)
    password: StrictStr = Field(min_length=1, max_length=200)

    @field_validator("usuario")
    @classmethod
    def validar_usuario_no_vacio(cls, valor: str) -> str:
        limpio = valor.strip()
        if not limpio:
            raise ValueError("El usuario no puede estar vacío.")
        return limpio


class LoginResponse(BaseModel):
    """Respuesta 200 OK de POST /api/login."""

    token: str
    tipo: Literal["Bearer"] = "Bearer"
    expiraEn: int
    usuario: str
    clienteId: str


MAX_CHAT_HISTORY_MESSAGES = 200
MAX_CHAT_MESSAGE_CHARS = 8000


class MensajeChat(BaseModel):
    """Mensaje previo en el historial de POST /api/chat."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: StrictStr = Field(max_length=MAX_CHAT_MESSAGE_CHARS)


class ChatRequest(BaseModel):
    """Body JSON de POST /api/chat."""

    model_config = ConfigDict(extra="forbid")

    message: StrictStr
    history: list[MensajeChat] = Field(
        default_factory=list, max_length=MAX_CHAT_HISTORY_MESSAGES
    )


class ChatResponse(BaseModel):
    """Respuesta 200 OK de POST /api/chat."""

    answer: str
    citations: list[CitaRespuesta]
    sufficientEvidence: bool
    searchQuestion: str | None
