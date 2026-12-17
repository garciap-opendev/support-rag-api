"""Búsqueda vectorial de fragmentos por cliente usando pgvector (M2-05).

No depende de HTTP: recibe el clienteId ya validado.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import Chunk, Document
from app.services.embeddings import get_embedding_provider

HNSW_EF_SEARCH_MINIMO = 40


@dataclass(frozen=True)
class ResultadoBusqueda:
    """Fragmento recuperado por similitud vectorial junto con su score y metadatos."""

    fragmento: str
    score: float
    document_id: UUID
    filename: str
    source: str
    repo: str | None
    path: str | None
    pagina: int | None
    chunk_index: int
    chunk_id: UUID


def buscar_fragmentos(
    db: Session,
    cliente_id: str,
    pregunta: str,
    k: int = 5,
    repos: list[str] | None = None,
) -> list[ResultadoBusqueda]:
    """Busca los k fragmentos más cercanos a la pregunta para un cliente dado.

    Configura `hnsw.iterative_scan = strict_order` y `hnsw.ef_search` con `SET LOCAL`
    dentro de la transacción activa de la sesión para que el índice HNSW siga
    escaneando hasta completar `k` resultados del cliente (pgvector >= 0.8).
    """
    if not isinstance(pregunta, str) or not pregunta.strip():
        raise ValueError("La pregunta no puede estar vacía.")
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise ValueError("El parámetro k debe ser un entero mayor o igual a 1.")

    vector_pregunta = get_embedding_provider().embed_query(pregunta)

    distancia = Chunk.embedding.cosine_distance(vector_pregunta).label("distancia")
    consulta = (
        select(
            Chunk.content,
            distancia,
            Document.id,
            Document.filename,
            Document.source,
            Document.repo,
            Document.path,
            Chunk.page_number,
            Chunk.chunk_index,
            Chunk.id,
        )
        .join(Document, Chunk.document_id == Document.id)
        .where(Document.client_id == cliente_id)
    )
    if repos:
        consulta = consulta.where(Document.repo.in_(repos))

    consulta = consulta.order_by(distancia).limit(k)

    ef_search = max(HNSW_EF_SEARCH_MINIMO, k)
    db.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    db.execute(text(f"SET LOCAL hnsw.ef_search = {ef_search}"))

    filas = db.execute(consulta).all()
    return [
        ResultadoBusqueda(
            fragmento=fila[0],
            score=1.0 - float(fila[1]),
            document_id=fila[2],
            filename=fila[3],
            source=fila[4],
            repo=fila[5],
            path=fila[6],
            pagina=fila[7],
            chunk_index=fila[8],
            chunk_id=fila[9],
        )
        for fila in filas
    ]
