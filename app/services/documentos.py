"""Listado y borrado de los documentos de un cliente (#22).

No depende de HTTP: recibe el clienteId ya validado.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import Chunk, Document


class DocumentoNoEncontradoError(Exception):
    """El documento no existe o pertenece a otro cliente (no se distingue a propósito)."""

    def __init__(self, document_id: UUID) -> None:
        super().__init__("El documento no existe.")
        self.document_id = document_id


@dataclass(frozen=True)
class DocumentoListado:
    """Datos de un documento para el listado (sin el texto completo ni los embeddings)."""

    id: UUID
    filename: str
    file_hash: str
    source: str
    repo: str | None
    path: str | None
    commit_sha: str | None
    chunks_count: int
    created_at: datetime


def listar_documentos(db: Session, cliente_id: str) -> list[DocumentoListado]:
    """Documentos del cliente con su cantidad de chunks, del más nuevo al más viejo."""
    cantidad_chunks = func.count(Chunk.id)
    consulta = (
        select(
            Document.id,
            Document.filename,
            Document.file_hash,
            Document.source,
            Document.repo,
            Document.path,
            Document.commit_sha,
            cantidad_chunks,
            Document.created_at,
        )
        .outerjoin(Chunk, Chunk.document_id == Document.id)
        .where(Document.client_id == cliente_id)
        .group_by(Document.id)
        .order_by(Document.created_at.desc(), Document.id)
    )
    return [
        DocumentoListado(
            id=fila[0],
            filename=fila[1],
            file_hash=fila[2],
            source=fila[3],
            repo=fila[4],
            path=fila[5],
            commit_sha=fila[6],
            chunks_count=fila[7],
            created_at=fila[8],
        )
        for fila in db.execute(consulta).all()
    ]


def borrar_documento(db: Session, cliente_id: str, document_id: UUID) -> None:
    """Borra el documento del cliente y sus chunks en una sola transacción.

    Si no existe o es de otro cliente, lanza DocumentoNoEncontradoError sin tocar nada.
    Los chunks se borran explícitamente (además de la cascada de la FK) para no cargar
    los embeddings en memoria.
    """
    encontrado = db.scalar(
        select(Document.id).where(
            Document.id == document_id, Document.client_id == cliente_id
        )
    )
    if encontrado is None:
        raise DocumentoNoEncontradoError(document_id)
    db.execute(delete(Chunk).where(Chunk.document_id == document_id))
    db.execute(
        delete(Document).where(
            Document.id == document_id, Document.client_id == cliente_id
        )
    )
    db.commit()
