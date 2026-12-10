from collections.abc import Callable
from dataclasses import dataclass
import hashlib
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Chunk, Document
from app.services.chunker import TextChunk, chunk_pages
from app.services.documentos import DocumentoNoEncontradoError
from app.services.embeddings import EmbeddingError, get_embedding_provider
from app.services.md_extractor import MDWithoutTextError, extract_text_from_md
from app.services.pdf_extractor import (
    PageText,
    PDFExtractionError,
    PDFWithoutTextError,
    extract_text_from_pdf,
)


class IngestionError(Exception):
    """Raised when document ingestion fails during processing or persistence."""


class DocumentoDuplicadoError(Exception):
    """El contenido nuevo ya está indexado en otro documento del mismo cliente."""

    def __init__(self, documento_existente_id: UUID | None) -> None:
        mensaje = "Ya existe otro documento de este cliente con el mismo contenido."
        if documento_existente_id is not None:
            mensaje = (
                "Ya existe otro documento de este cliente con el mismo contenido "
                f"(documentId={documento_existente_id})."
            )
        super().__init__(mensaje)
        self.documento_existente_id = documento_existente_id


@dataclass(frozen=True)
class IngestionResult:
    """Result returned by PDF document ingestion."""

    document_id: UUID
    chunks_count: int
    already_indexed: bool


@dataclass(frozen=True)
class ActualizacionResult:
    """Resultado de actualizar un documento existente (PUT)."""

    document_id: UUID
    chunks_count: int
    updated: bool


@dataclass(frozen=True)
class _ContenidoProcesado:
    """Texto completo, fragmentos y embeddings listos para persistir."""

    full_content: str
    text_chunks: list[TextChunk]
    embeddings: list[list[float]]


def ingest_pdf_document(
    db: Session,
    client_id: str,
    filename: str,
    file_bytes: bytes,
) -> IngestionResult:
    """Ingest a PDF document idempotently for a client and persist chunks with embeddings."""
    return _ingest_document(
        db,
        client_id,
        filename,
        file_bytes,
        extract_text_from_pdf,
        lambda: PDFWithoutTextError("No se generaron fragmentos de texto a partir del PDF."),
    )


def ingest_markdown_document(
    db: Session,
    client_id: str,
    filename: str,
    file_bytes: bytes,
) -> IngestionResult:
    """Igual que `ingest_pdf_document`, pero lee el texto con el lector de .md."""
    return _ingest_document(
        db,
        client_id,
        filename,
        file_bytes,
        extract_text_from_md,
        lambda: MDWithoutTextError("El archivo .md no contiene texto para indexar."),
    )


def _contar_chunks(db: Session, document_id: UUID) -> int:
    """Cantidad de fragmentos guardados para un documento."""
    return (
        db.scalar(select(func.count(Chunk.id)).where(Chunk.document_id == document_id))
        or 0
    )


def _procesar_contenido(
    file_bytes: bytes,
    extraer_paginas: Callable[[bytes], list[PageText]],
    error_sin_texto: Callable[[], Exception],
) -> _ContenidoProcesado:
    """Extrae el texto, fragmenta y genera embeddings (sin tocar la base de datos)."""
    try:
        pages = extraer_paginas(file_bytes)
    except PDFWithoutTextError:
        # Problema del archivo enviado, no del servidor: lo resuelve el endpoint (400).
        raise
    except PDFExtractionError as exc:
        raise IngestionError(str(exc)) from exc

    text_chunks = chunk_pages(pages, settings.chunk_size, settings.chunk_overlap)
    if not text_chunks:
        raise error_sin_texto()

    full_content = "\n\n".join(page.text.strip() for page in pages if page.text.strip())

    try:
        provider = get_embedding_provider()
        embeddings = provider.embed_texts([chunk.content for chunk in text_chunks])
    except EmbeddingError as exc:
        raise IngestionError(str(exc)) from exc
    except Exception as exc:
        raise IngestionError(f"Error al generar embeddings: {exc}") from exc

    if len(embeddings) != len(text_chunks):
        raise IngestionError(
            "La cantidad de embeddings generados no coincide con la cantidad de fragmentos."
        )

    return _ContenidoProcesado(
        full_content=full_content, text_chunks=text_chunks, embeddings=embeddings
    )


def _filas_chunks(document_id: UUID, contenido: _ContenidoProcesado) -> list[Chunk]:
    """Arma las filas `Chunk` (fragmento + embedding) de un documento."""
    return [
        Chunk(
            document_id=document_id,
            chunk_index=chunk.chunk_index,
            page_number=chunk.page_number,
            content=chunk.content,
            embedding=embedding,
        )
        for chunk, embedding in zip(
            contenido.text_chunks, contenido.embeddings, strict=True
        )
    ]


def _ingest_document(
    db: Session,
    client_id: str,
    filename: str,
    file_bytes: bytes,
    extraer_paginas: Callable[[bytes], list[PageText]],
    error_sin_texto: Callable[[], Exception],
) -> IngestionResult:
    """Flujo común: deduplica por hash, extrae el texto, fragmenta, genera embeddings y guarda."""
    file_hash = hashlib.sha256(file_bytes).hexdigest()

    existing = db.scalar(
        select(Document).where(
            Document.client_id == client_id,
            Document.file_hash == file_hash,
            Document.source == "upload",
        )
    )
    if existing is not None:
        return IngestionResult(
            document_id=existing.id,
            chunks_count=_contar_chunks(db, existing.id),
            already_indexed=True,
        )

    contenido = _procesar_contenido(file_bytes, extraer_paginas, error_sin_texto)

    try:
        doc = Document(
            client_id=client_id,
            filename=filename,
            file_hash=file_hash,
            content=contenido.full_content,
            source="upload",
            repo=None,
            path=None,
            commit_sha=None,
        )
        db.add(doc)
        db.flush()

        chunk_rows = _filas_chunks(doc.id, contenido)
        db.add_all(chunk_rows)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise IngestionError(
            "Error al guardar el documento y sus fragmentos en la base de datos."
        ) from exc
    except Exception as exc:
        db.rollback()
        raise IngestionError(f"Error inesperado durante la ingesta: {exc}") from exc

    return IngestionResult(
        document_id=doc.id,
        chunks_count=len(chunk_rows),
        already_indexed=False,
    )


def update_pdf_document(
    db: Session,
    client_id: str,
    document_id: UUID,
    filename: str,
    file_bytes: bytes,
) -> ActualizacionResult:
    """Reemplaza el contenido de un documento existente del cliente con un PDF nuevo."""
    return _update_document(
        db,
        client_id,
        document_id,
        filename,
        file_bytes,
        extract_text_from_pdf,
        lambda: PDFWithoutTextError("No se generaron fragmentos de texto a partir del PDF."),
    )


def update_markdown_document(
    db: Session,
    client_id: str,
    document_id: UUID,
    filename: str,
    file_bytes: bytes,
) -> ActualizacionResult:
    """Igual que `update_pdf_document`, pero lee el texto con el lector de .md."""
    return _update_document(
        db,
        client_id,
        document_id,
        filename,
        file_bytes,
        extract_text_from_md,
        lambda: MDWithoutTextError("El archivo .md no contiene texto para indexar."),
    )


def _update_document(
    db: Session,
    client_id: str,
    document_id: UUID,
    filename: str,
    file_bytes: bytes,
    extraer_paginas: Callable[[bytes], list[PageText]],
    error_sin_texto: Callable[[], Exception],
) -> ActualizacionResult:
    """Reemplaza contenido, fragmentos y embeddings de un documento del cliente.

    - El documento se busca siempre por `id` **y** `client_id`: si no existe o es de otro
      cliente lanza `DocumentoNoEncontradoError` (no se distingue a propósito).
    - Si el archivo tiene el mismo hash que el documento, no se reprocesa (`updated=False`).
    - Si el hash coincide con **otro** documento del cliente, lanza `DocumentoDuplicadoError`
      para mantener la deduplicación `UNIQUE (client_id, file_hash)`.
    - Texto y embeddings se calculan antes de escribir; después, borrar los chunks viejos,
      actualizar el documento e insertar los chunks nuevos ocurre en una sola transacción
      (`flush` + `commit`, `rollback` ante cualquier error).
    """
    file_hash = hashlib.sha256(file_bytes).hexdigest()

    # FOR UPDATE: serializa PUTs concurrentes sobre el mismo documento hasta el commit/rollback.
    doc = db.scalar(
        select(Document)
        .where(Document.id == document_id, Document.client_id == client_id)
        .with_for_update()
    )
    if doc is None:
        db.rollback()
        raise DocumentoNoEncontradoError(document_id)

    if doc.file_hash == file_hash:
        chunks_count = _contar_chunks(db, document_id)
        db.rollback()  # libera el lock: no hay nada que escribir
        return ActualizacionResult(
            document_id=document_id, chunks_count=chunks_count, updated=False
        )

    otro_id = db.scalar(
        select(Document.id).where(
            Document.client_id == client_id,
            Document.file_hash == file_hash,
            Document.source == "upload",
            Document.id != document_id,
        )
    )
    if otro_id is not None:
        db.rollback()
        raise DocumentoDuplicadoError(otro_id)

    try:
        contenido = _procesar_contenido(file_bytes, extraer_paginas, error_sin_texto)
    except Exception:
        db.rollback()
        raise

    try:
        db.execute(delete(Chunk).where(Chunk.document_id == document_id))
        doc.filename = filename
        doc.file_hash = file_hash
        doc.content = contenido.full_content
        db.flush()

        chunk_rows = _filas_chunks(document_id, contenido)
        db.add_all(chunk_rows)
        db.flush()
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "uq_documents_client_hash" in str(exc.orig if exc.orig is not None else exc):
            # Carrera: otro request indexó el mismo contenido entre la verificación y el commit.
            raise DocumentoDuplicadoError(None) from exc
        raise IngestionError(
            "Error al actualizar el documento y sus fragmentos en la base de datos."
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise IngestionError(
            "Error al actualizar el documento y sus fragmentos en la base de datos."
        ) from exc
    except Exception as exc:
        db.rollback()
        raise IngestionError(f"Error inesperado durante la actualización: {exc}") from exc

    return ActualizacionResult(
        document_id=document_id,
        chunks_count=len(chunk_rows),
        updated=True,
    )
