from collections.abc import Callable
from dataclasses import dataclass
import hashlib
from pathlib import PurePosixPath
from typing import Literal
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
from app.services.tipos_archivo import (
    EXTENSIONES_PERMITIDAS,
    TipoArchivo,
    TipoNoPermitidoError,
    detectar_tipo,
    validar_contenido,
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


AccionIngestaRepo = Literal["creado", "actualizado", "sin_cambios"]


@dataclass(frozen=True)
class ResultadoIngestaRepo:
    """Resultado de ingestar o actualizar un archivo proveniente de un repositorio."""

    document_id: UUID
    chunks_count: int
    accion: AccionIngestaRepo


@dataclass(frozen=True)
class _ContenidoProcesado:
    """Texto completo, fragmentos y embeddings listos para persistir."""

    full_content: str
    text_chunks: list[TextChunk]
    embeddings: list[list[float]]


def _extractor_para_tipo(
    tipo: TipoArchivo,
) -> tuple[Callable[[bytes], list[PageText]], Callable[[], Exception]]:
    """Devuelve el extractor de páginas y la fábrica de error 'sin texto' según `tipo`."""
    if tipo is TipoArchivo.PDF:
        return (
            extract_text_from_pdf,
            lambda: PDFWithoutTextError(
                "No se generaron fragmentos de texto a partir del PDF."
            ),
        )
    if tipo is TipoArchivo.MD:
        return (
            extract_text_from_md,
            lambda: MDWithoutTextError("El archivo .md no contiene texto para indexar."),
        )
    raise TipoNoPermitidoError()


def _procesar_archivo(filename: str, file_bytes: bytes) -> _ContenidoProcesado:
    """Detecta el tipo por extensión, valida su contenido y extrae/fragmenta/vectoriza."""
    tipo = detectar_tipo(filename)
    validar_contenido(tipo, file_bytes)
    extraer_paginas, error_sin_texto = _extractor_para_tipo(tipo)
    return _procesar_contenido(file_bytes, extraer_paginas, error_sin_texto)


def ingest_pdf_document(
    db: Session,
    client_id: str,
    filename: str,
    file_bytes: bytes,
) -> IngestionResult:
    """Ingest a PDF document idempotently for a client and persist chunks with embeddings."""
    extraer_paginas, error_sin_texto = _extractor_para_tipo(TipoArchivo.PDF)
    return _ingest_document(
        db,
        client_id,
        filename,
        file_bytes,
        extraer_paginas,
        error_sin_texto,
    )


def ingest_markdown_document(
    db: Session,
    client_id: str,
    filename: str,
    file_bytes: bytes,
) -> IngestionResult:
    """Igual que `ingest_pdf_document`, pero lee el texto con el lector de .md."""
    extraer_paginas, error_sin_texto = _extractor_para_tipo(TipoArchivo.MD)
    return _ingest_document(
        db,
        client_id,
        filename,
        file_bytes,
        extraer_paginas,
        error_sin_texto,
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


def _reemplazar_chunks_documento(
    db: Session,
    doc: Document,
    filename: str,
    file_hash: str,
    contenido: _ContenidoProcesado,
    *,
    commit_sha: str | None = None,
    actualizar_commit_sha: bool = False,
) -> list[Chunk]:
    """Borra los chunks viejos, actualiza el documento e inserta los chunks nuevos.

    No hace commit ni rollback: el llamador controla la transacción y las excepciones.
    """
    db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    doc.filename = filename
    doc.file_hash = file_hash
    doc.content = contenido.full_content
    if actualizar_commit_sha:
        doc.commit_sha = commit_sha
    db.flush()

    chunk_rows = _filas_chunks(doc.id, contenido)
    db.add_all(chunk_rows)
    db.flush()
    return chunk_rows


def _es_violacion_indice(exc: IntegrityError, nombre_indice: str) -> bool:
    """Indica si un `IntegrityError` corresponde al índice o restricción dado."""
    detalle = str(exc.orig if exc.orig is not None else exc)
    return nombre_indice in detalle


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
    extraer_paginas, error_sin_texto = _extractor_para_tipo(TipoArchivo.PDF)
    return _update_document(
        db,
        client_id,
        document_id,
        filename,
        file_bytes,
        extraer_paginas,
        error_sin_texto,
    )


def update_markdown_document(
    db: Session,
    client_id: str,
    document_id: UUID,
    filename: str,
    file_bytes: bytes,
) -> ActualizacionResult:
    """Igual que `update_pdf_document`, pero lee el texto con el lector de .md."""
    extraer_paginas, error_sin_texto = _extractor_para_tipo(TipoArchivo.MD)
    return _update_document(
        db,
        client_id,
        document_id,
        filename,
        file_bytes,
        extraer_paginas,
        error_sin_texto,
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
        chunk_rows = _reemplazar_chunks_documento(
            db, doc, filename, file_hash, contenido
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _es_violacion_indice(exc, "uq_documents_client_hash"):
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


def _validar_campo_repo(valor: str, nombre: str) -> str:
    """Valida que un campo de repositorio (`repo`, `commit_sha`) sea un string no vacío."""
    if not isinstance(valor, str) or not valor.strip():
        raise ValueError(f"El campo '{nombre}' debe ser un texto no vacío.")
    return valor.strip()


def normalizar_path_repo(path: str) -> str:
    """Normaliza una ruta relativa dentro de un repositorio y valida que sea `.md` o `.pdf`.

    - Recorta espacios extremos (`strip()`), reemplaza `\\` por `/` y quita prefijos `./` y `/`.
    - Rechaza rutas vacías, terminadas en `/` o con segmentos `..`.
    - Solo acepta archivos con extensión `.md` o `.pdf` (sin distinguir mayúsculas).
    """
    if not isinstance(path, str):
        raise ValueError("El path del archivo debe ser un texto no vacío.")

    limpio = path.strip().replace("\\", "/")
    if not limpio:
        raise ValueError("El path del archivo no puede estar vacío.")

    while limpio.startswith("./") or limpio.startswith("/"):
        limpio = limpio[2:] if limpio.startswith("./") else limpio[1:]

    if not limpio or limpio == ".":
        raise ValueError("El path del archivo no puede estar vacío.")

    if limpio.endswith("/"):
        raise ValueError("El path del archivo no puede terminar en '/'.")

    segmentos_raw = limpio.split("/")
    if any(seg == ".." for seg in segmentos_raw):
        raise ValueError("El path del archivo no puede contener segmentos '..'.")

    segmentos = [seg for seg in segmentos_raw if seg and seg != "."]
    if not segmentos:
        raise ValueError("El path del archivo no puede estar vacío.")

    normalizado = "/".join(segmentos)
    filename = segmentos[-1]
    if PurePosixPath(filename).suffix.lower() not in EXTENSIONES_PERMITIDAS:
        raise ValueError(
            f"Tipo de archivo no permitido para repositorios: '{normalizado}'. "
            "Solo se aceptan archivos .md y .pdf."
        )
    return normalizado


def _buscar_doc_repo(
    db: Session,
    client_id: str,
    repo: str,
    path: str,
    *,
    source: str = "github",
    bloquear: bool = False,
) -> Document | None:
    """Busca un documento de repositorio por su identidad `(client_id, source, repo, path)`."""
    stmt = select(Document).where(
        Document.client_id == client_id,
        Document.repo == repo,
        Document.path == path,
        Document.source == source,
    )
    if bloquear:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalar(stmt)


def ingest_repo_document(
    db: Session,
    client_id: str,
    repo: str,
    path: str,
    commit_sha: str,
    file_bytes: bytes,
    source: str = "github",
) -> ResultadoIngestaRepo:
    """Ingesta o reemplaza un archivo `.md` o `.pdf` proveniente de un repositorio Git.

    La identidad del documento es `(client_id, repo, path)` con `source` igual al proveedor
    (`'github'`, `'gitlab'`, etc.), no el hash del contenido (el mismo contenido puede coexistir
    con uploads o en otros repos/paths).

    - Si no existe: procesa texto/chunks/embeddings, crea el documento y sus chunks
      → `accion="creado"`. Ante una carrera en `uq_documents_client_repo_path`, hace
      rollback y reintenta una sola vez.
    - Si existe con el mismo `file_hash`: no reprocesa; si `commit_sha` cambió, actualiza
      solo `commit_sha` → `accion="sin_cambios"`.
    - Si existe con otro `file_hash`: procesa antes de escribir, bloquea la fila con
      `FOR UPDATE`, vuelve a verificar el hash y reemplaza metadatos y chunks en una sola
      transacción manteniendo el `document_id` → `accion="actualizado"`.
    """
    repo_normalizado = _validar_campo_repo(repo, "repo")
    commit_sha_normalizado = _validar_campo_repo(commit_sha, "commit_sha")
    source_normalizado = _validar_campo_repo(source, "source").lower()
    if source_normalizado == "upload":
        raise ValueError("El campo 'source' de un repositorio no puede ser 'upload'.")
    path_normalizado = normalizar_path_repo(path)
    filename = path_normalizado.rsplit("/", 1)[-1]
    file_hash = hashlib.sha256(file_bytes).hexdigest()

    return _ingestar_doc_repo(
        db=db,
        client_id=client_id,
        repo=repo_normalizado,
        path=path_normalizado,
        filename=filename,
        commit_sha=commit_sha_normalizado,
        source=source_normalizado,
        file_bytes=file_bytes,
        file_hash=file_hash,
        puede_reintentar=True,
        contenido_previo=None,
    )


def _ingestar_doc_repo(
    *,
    db: Session,
    client_id: str,
    repo: str,
    path: str,
    filename: str,
    commit_sha: str,
    source: str,
    file_bytes: bytes,
    file_hash: str,
    puede_reintentar: bool,
    contenido_previo: _ContenidoProcesado | None,
) -> ResultadoIngestaRepo:
    """Implementación interna con reintento único ante carrera en la creación."""
    try:
        existing = _buscar_doc_repo(db, client_id, repo, path, source=source)
    except SQLAlchemyError as exc:
        db.rollback()
        raise IngestionError(
            "Error al consultar el documento del repositorio en la base de datos."
        ) from exc

    if existing is None:
        contenido = contenido_previo or _procesar_archivo(filename, file_bytes)
        try:
            doc = Document(
                client_id=client_id,
                filename=filename,
                file_hash=file_hash,
                content=contenido.full_content,
                source=source,
                repo=repo,
                path=path,
                commit_sha=commit_sha,
            )
            db.add(doc)
            db.flush()

            chunk_rows = _filas_chunks(doc.id, contenido)
            db.add_all(chunk_rows)
            db.flush()
            doc_id = doc.id
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if _es_violacion_indice(exc, "uq_documents_client_repo_path") and puede_reintentar:
                return _ingestar_doc_repo(
                    db=db,
                    client_id=client_id,
                    repo=repo,
                    path=path,
                    filename=filename,
                    commit_sha=commit_sha,
                    source=source,
                    file_bytes=file_bytes,
                    file_hash=file_hash,
                    puede_reintentar=False,
                    contenido_previo=contenido,
                )
            if _es_violacion_indice(exc, "uq_documents_client_hash"):
                raise IngestionError(
                    "La base tiene la restricción vieja UNIQUE (client_id, file_hash), que "
                    "impide guardar documentos de repositorios con contenido repetido. "
                    "Hay que recrear la base (ver docs/base-de-datos.md)."
                ) from exc
            raise IngestionError(
                "Error al guardar el documento del repositorio y sus fragmentos en la base de datos."
            ) from exc
        except SQLAlchemyError as exc:
            db.rollback()
            raise IngestionError(
                "Error al guardar el documento del repositorio y sus fragmentos en la base de datos."
            ) from exc
        except Exception as exc:
            db.rollback()
            raise IngestionError(
                f"Error inesperado durante la ingesta del repositorio: {exc}"
            ) from exc

        return ResultadoIngestaRepo(
            document_id=doc_id,
            chunks_count=len(chunk_rows),
            accion="creado",
        )

    if existing.file_hash == file_hash:
        doc_id = existing.id
        try:
            chunks_count = _contar_chunks(db, doc_id)
            if existing.commit_sha != commit_sha:
                existing.commit_sha = commit_sha
                db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            raise IngestionError(
                "Error al actualizar el commit del documento del repositorio en la base de datos."
            ) from exc
        except Exception as exc:
            db.rollback()
            raise IngestionError(
                f"Error inesperado durante la ingesta del repositorio: {exc}"
            ) from exc

        return ResultadoIngestaRepo(
            document_id=doc_id,
            chunks_count=chunks_count,
            accion="sin_cambios",
        )

    # Existe con otro file_hash: procesar antes de bloquear y escribir.
    contenido = contenido_previo or _procesar_archivo(filename, file_bytes)

    try:
        doc = _buscar_doc_repo(db, client_id, repo, path, source=source, bloquear=True)
        if doc is None:
            db.rollback()
            if puede_reintentar:
                return _ingestar_doc_repo(
                    db=db,
                    client_id=client_id,
                    repo=repo,
                    path=path,
                    filename=filename,
                    commit_sha=commit_sha,
                    source=source,
                    file_bytes=file_bytes,
                    file_hash=file_hash,
                    puede_reintentar=False,
                    contenido_previo=contenido,
                )
            raise IngestionError(
                "El documento del repositorio dejó de existir durante la actualización."
            )

        doc_id = doc.id
        if doc.file_hash == file_hash:
            chunks_count = _contar_chunks(db, doc_id)
            if doc.commit_sha != commit_sha:
                doc.commit_sha = commit_sha
                db.commit()
            else:
                db.rollback()
            return ResultadoIngestaRepo(
                document_id=doc_id,
                chunks_count=chunks_count,
                accion="sin_cambios",
            )

        chunk_rows = _reemplazar_chunks_documento(
            db,
            doc,
            filename,
            file_hash,
            contenido,
            commit_sha=commit_sha,
            actualizar_commit_sha=True,
        )
        db.commit()
    except IngestionError:
        raise
    except SQLAlchemyError as exc:
        db.rollback()
        raise IngestionError(
            "Error al actualizar el documento del repositorio y sus fragmentos en la base de datos."
        ) from exc
    except Exception as exc:
        db.rollback()
        raise IngestionError(
            f"Error inesperado durante la actualización del repositorio: {exc}"
        ) from exc

    return ResultadoIngestaRepo(
        document_id=doc_id,
        chunks_count=len(chunk_rows),
        accion="actualizado",
    )
