from collections.abc import Callable
from dataclasses import dataclass
import hashlib
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Chunk, Document
from app.services.chunker import chunk_pages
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


@dataclass(frozen=True)
class IngestionResult:
    """Result returned by PDF document ingestion."""

    document_id: UUID
    chunks_count: int
    already_indexed: bool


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
        )
    )
    if existing is not None:
        chunks_count = (
            db.scalar(
                select(func.count(Chunk.id)).where(Chunk.document_id == existing.id)
            )
            or 0
        )
        return IngestionResult(
            document_id=existing.id,
            chunks_count=chunks_count,
            already_indexed=True,
        )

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

    try:
        doc = Document(
            client_id=client_id,
            filename=filename,
            file_hash=file_hash,
            content=full_content,
            source="upload",
            repo=None,
            path=None,
            commit_sha=None,
        )
        db.add(doc)
        db.flush()

        chunk_rows = [
            Chunk(
                document_id=doc.id,
                chunk_index=chunk.chunk_index,
                page_number=chunk.page_number,
                content=chunk.content,
                embedding=embedding,
            )
            for chunk, embedding in zip(text_chunks, embeddings, strict=True)
        ]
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
