"""Tests de integración de búsqueda vectorial contra PostgreSQL + pgvector."""

from collections.abc import Callable
import hashlib
import math

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.sql.expression import ClauseElement, Executable

from app.config import settings
from app.models import Chunk, Cliente, Document
from app.services.busqueda import buscar_fragmentos
from app.services.embeddings import FakeEmbeddingProvider


class _Explain(Executable, ClauseElement):
    """Envuelve una consulta SQLAlchemy para ejecutarla con EXPLAIN en PostgreSQL."""

    inherit_cache = False

    def __init__(self, stmt: object) -> None:
        self.stmt = stmt


@compiles(_Explain, "postgresql")
def _compilar_explain(element: _Explain, compiler, **kw) -> str:
    return "EXPLAIN " + compiler.process(element.stmt, **kw)


def _sembrar_documento(
    db: Session,
    *,
    client_id: str,
    filename: str,
    chunks: list[tuple[str, int | None, list[float]]],
    source: str = "upload",
    repo: str | None = None,
    path: str | None = None,
    clave_hash: str | None = None,
) -> Document:
    """Inserta un documento y sus chunks con vectores explícitos en la base de pruebas."""
    contenido = "\n\n".join(texto for texto, _, _ in chunks)
    base_hash = clave_hash or f"{client_id}:{filename}:{repo}:{path}:{contenido}"
    doc = Document(
        client_id=client_id,
        filename=filename,
        file_hash=hashlib.sha256(base_hash.encode("utf-8")).hexdigest(),
        content=contenido,
        source=source,
        repo=repo,
        path=path,
    )
    db.add(doc)
    db.flush()

    db.add_all(
        [
            Chunk(
                document_id=doc.id,
                chunk_index=idx,
                page_number=pagina,
                content=texto,
                embedding=vector,
            )
            for idx, (texto, pagina, vector) in enumerate(chunks)
        ]
    )
    db.commit()
    return doc


def _vector_a_angulo(base_unitaria: list[float], angulo_rad: float, eje: int) -> list[float]:
    """Construye un vector unitario a una distancia coseno exacta (1 - cos(angulo)) de la base."""
    dim = len(base_unitaria)
    idx = eje % dim
    if abs(base_unitaria[idx]) > 0.9:
        idx = (idx + 1) % dim

    proyeccion = base_unitaria[idx]
    ortogonal = [-proyeccion * v for v in base_unitaria]
    ortogonal[idx] += 1.0
    norma = math.sqrt(sum(v * v for v in ortogonal))
    ortogonal = [v / norma for v in ortogonal]

    c = math.cos(angulo_rad)
    s = math.sin(angulo_rad)
    return [c * b + s * u for b, u in zip(base_unitaria, ortogonal, strict=True)]


@pytest.mark.integracion
def test_buscar_texto_exacto_devuelve_chunk_primero_con_score_uno_y_metadatos(
    db_integracion: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Consultar con el texto exacto de un chunk lo trae primero con score ≈ 1 y metadatos."""
    monkeypatch.setattr(settings, "embedding_provider", "fake")
    provider = FakeEmbeddingProvider(dimension=settings.embedding_dimension)

    textos = [
        ("Introducción general al portal de auditoría.", 1),
        ("Para registrar un débito seleccione el motivo y confirme el monto.", 4),
        ("El cierre mensual consolida las auditorías aprobadas.", 9),
    ]
    vectores = provider.embed_texts([t for t, _ in textos])
    doc = _sembrar_documento(
        db_integracion,
        client_id="omint",
        filename="Manual_OMINT_Auditor.pdf",
        source="upload",
        chunks=[(t, pag, vec) for (t, pag), vec in zip(textos, vectores, strict=True)],
    )

    pregunta = textos[1][0]
    resultados = buscar_fragmentos(db_integracion, "omint", pregunta, k=3)

    assert len(resultados) == 3
    primero = resultados[0]
    assert primero.fragmento == pregunta
    assert primero.score == pytest.approx(1.0, abs=1e-5)
    assert primero.document_id == doc.id
    assert primero.filename == "Manual_OMINT_Auditor.pdf"
    assert primero.source == "upload"
    assert primero.repo is None
    assert primero.path is None
    assert primero.pagina == 4
    assert primero.chunk_index == 1


@pytest.mark.integracion
def test_aislamiento_entre_clientes_con_mismo_contenido(
    db_integracion: Session,
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El mismo contenido cargado para dos clientes nunca se cruza en la búsqueda."""
    monkeypatch.setattr(settings, "embedding_provider", "fake")
    crear_cliente("demo", "Demo")
    provider = FakeEmbeddingProvider(dimension=settings.embedding_dimension)

    texto_compartido = "Procedimiento para aprobar un dictamen en auditoría de terreno."
    vector = provider.embed_texts([texto_compartido])[0]

    doc_omint = _sembrar_documento(
        db_integracion,
        client_id="omint",
        filename="manual_omint.pdf",
        chunks=[(texto_compartido, 2, vector)],
    )
    doc_demo = _sembrar_documento(
        db_integracion,
        client_id="demo",
        filename="manual_demo.pdf",
        chunks=[(texto_compartido, 2, vector)],
    )

    resultados_omint = buscar_fragmentos(db_integracion, "omint", texto_compartido, k=5)
    assert len(resultados_omint) == 1
    assert resultados_omint[0].document_id == doc_omint.id
    assert resultados_omint[0].filename == "manual_omint.pdf"

    resultados_demo = buscar_fragmentos(db_integracion, "demo", texto_compartido, k=5)
    assert len(resultados_demo) == 1
    assert resultados_demo[0].document_id == doc_demo.id
    assert resultados_demo[0].filename == "manual_demo.pdf"


@pytest.mark.integracion
def test_devuelve_k_resultados_con_hnsw_cuando_otro_cliente_domina_el_indice(
    db_integracion: Session,
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con HNSW forzado y 300 chunks de otro cliente más cercanos, omint igual recibe k=5."""
    monkeypatch.setattr(settings, "embedding_provider", "fake")
    crear_cliente("otro", "Otro Cliente")

    pregunta = "¿Cómo cargo una alerta de internación?"
    vector_pregunta = FakeEmbeddingProvider(
        dimension=settings.embedding_dimension
    ).embed_query(pregunta)

    # 300 chunks de 'otro' muy cercanos a la pregunta (ángulos 0.01..0.10 rad -> dist ~0.00005..0.005).
    chunks_otro = [
        (
            f"Chunk cercano de otro cliente #{i}",
            1,
            _vector_a_angulo(vector_pregunta, 0.01 + (i * 0.0003), eje=i),
        )
        for i in range(300)
    ]
    _sembrar_documento(
        db_integracion,
        client_id="otro",
        filename="masivo_otro.pdf",
        chunks=chunks_otro,
    )

    # 10 chunks de 'omint' deliberadamente más lejanos que todos los de 'otro' (0.60..1.05 rad).
    chunks_omint = [
        (
            f"Chunk de omint #{i}",
            i + 1,
            _vector_a_angulo(vector_pregunta, 0.60 + (i * 0.05), eje=300 + i),
        )
        for i in range(10)
    ]
    doc_omint = _sembrar_documento(
        db_integracion,
        client_id="omint",
        filename="manual_omint.pdf",
        chunks=chunks_omint,
    )

    db_integracion.execute(text("ANALYZE chunks"))
    db_integracion.execute(text("ANALYZE documents"))
    db_integracion.commit()

    # Forzar índice HNSW dentro de la transacción (en una tabla chica de 310 filas,
    # sin enable_sort=off Postgres elige ix_chunks_document_id + Sort en vez del HNSW).
    db_integracion.execute(text("SET LOCAL enable_seqscan = off"))
    db_integracion.execute(text("SET LOCAL enable_sort = off"))

    distancia = Chunk.embedding.cosine_distance(vector_pregunta).label("distancia")
    consulta_plan = (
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
        )
        .join(Document, Chunk.document_id == Document.id)
        .where(Document.client_id == "omint")
        .order_by(distancia)
        .limit(5)
    )
    plan_lineas = db_integracion.execute(_Explain(consulta_plan)).scalars().all()
    plan_texto = "\n".join(plan_lineas)
    assert "Index Scan using ix_chunks_embedding_hnsw" in plan_texto, plan_texto
    assert "Nested Loop" in plan_texto, plan_texto

    resultados = buscar_fragmentos(db_integracion, "omint", pregunta, k=5)

    assert len(resultados) == 5
    assert all(r.document_id == doc_omint.id for r in resultados)
    assert all(r.filename == "manual_omint.pdf" for r in resultados)
    scores = [r.score for r in resultados]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.integracion
def test_cliente_sin_documentos_devuelve_lista_vacia(
    db_integracion: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si el cliente no tiene documentos ni chunks, devuelve lista vacía."""
    monkeypatch.setattr(settings, "embedding_provider", "fake")

    resultados = buscar_fragmentos(db_integracion, "omint", "¿Cómo importo un censo?", k=5)

    assert resultados == []


@pytest.mark.integracion
def test_filtro_por_repos_solo_devuelve_chunks_de_esos_repos(
    db_integracion: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """repos=['org/repo-a'] restringe los resultados a ese repositorio; None/[] no filtran."""
    monkeypatch.setattr(settings, "embedding_provider", "fake")
    provider = FakeEmbeddingProvider(dimension=settings.embedding_dimension)

    texto_a = "Guía de alertas del repositorio A."
    texto_b = "Guía de alertas del repositorio B."
    texto_upload = "Manual subido por archivo sin repositorio."
    vec_a, vec_b, vec_up = provider.embed_texts([texto_a, texto_b, texto_upload])

    doc_a = _sembrar_documento(
        db_integracion,
        client_id="omint",
        filename="alertas.md",
        source="github",
        repo="org/repo-a",
        path="docs/alertas.md",
        chunks=[(texto_a, None, vec_a)],
    )
    _sembrar_documento(
        db_integracion,
        client_id="omint",
        filename="alertas.md",
        source="github",
        repo="org/repo-b",
        path="docs/alertas.md",
        chunks=[(texto_b, None, vec_b)],
    )
    _sembrar_documento(
        db_integracion,
        client_id="omint",
        filename="manual.pdf",
        source="upload",
        chunks=[(texto_upload, 1, vec_up)],
    )

    filtrados = buscar_fragmentos(
        db_integracion, "omint", texto_b, k=5, repos=["org/repo-a"]
    )
    assert len(filtrados) == 1
    assert filtrados[0].document_id == doc_a.id
    assert filtrados[0].repo == "org/repo-a"
    assert filtrados[0].path == "docs/alertas.md"
    assert filtrados[0].source == "github"

    sin_filtro_none = buscar_fragmentos(db_integracion, "omint", texto_b, k=5, repos=None)
    sin_filtro_vacio = buscar_fragmentos(db_integracion, "omint", texto_b, k=5, repos=[])
    assert len(sin_filtro_none) == 3
    assert len(sin_filtro_vacio) == 3


@pytest.mark.integracion
def test_resultados_ordenados_por_score_descendente(
    db_integracion: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Los resultados llegan ordenados de mayor a menor score según distancia coseno."""
    monkeypatch.setattr(settings, "embedding_provider", "fake")
    pregunta = "¿Cómo elimino una alerta?"
    vector_pregunta = FakeEmbeddingProvider(
        dimension=settings.embedding_dimension
    ).embed_query(pregunta)

    angulos = [1.2, 0.2, 0.8, 0.05, 0.5]
    chunks = [
        (f"Fragmento ángulo {ang}", idx + 1, _vector_a_angulo(vector_pregunta, ang, eje=idx))
        for idx, ang in enumerate(angulos)
    ]
    _sembrar_documento(
        db_integracion,
        client_id="omint",
        filename="manual.pdf",
        chunks=chunks,
    )

    resultados = buscar_fragmentos(db_integracion, "omint", pregunta, k=5)

    assert len(resultados) == 5
    scores = [r.score for r in resultados]
    assert scores == sorted(scores, reverse=True)
    assert [r.fragmento for r in resultados] == [
        "Fragmento ángulo 0.05",
        "Fragmento ángulo 0.2",
        "Fragmento ángulo 0.5",
        "Fragmento ángulo 0.8",
        "Fragmento ángulo 1.2",
    ]


@pytest.mark.integracion
def test_buscar_fragmentos_chunk_id_existe_en_chunks_y_pertenece_al_cliente(
    db_integracion: Session,
    crear_cliente: Callable[..., Cliente],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cada chunk_id devuelto por buscar_fragmentos existe en chunks y pertenece al cliente consultado."""
    monkeypatch.setattr(settings, "embedding_provider", "fake")
    crear_cliente("demo", "Demo")
    provider = FakeEmbeddingProvider(dimension=settings.embedding_dimension)

    textos_omint = [
        ("Primer fragmento sobre autorización de prácticas.", 1),
        ("Segundo fragmento sobre carga de débitos en auditoría.", 2),
    ]
    vectores_omint = provider.embed_texts([t for t, _ in textos_omint])
    doc_omint = _sembrar_documento(
        db_integracion,
        client_id="omint",
        filename="manual_omint.pdf",
        chunks=[
            (texto, pagina, vec)
            for (texto, pagina), vec in zip(textos_omint, vectores_omint, strict=True)
        ],
    )
    _sembrar_documento(
        db_integracion,
        client_id="demo",
        filename="manual_demo.pdf",
        chunks=[
            (texto, pagina, vec)
            for (texto, pagina), vec in zip(textos_omint, vectores_omint, strict=True)
        ],
    )

    resultados = buscar_fragmentos(
        db_integracion,
        "omint",
        textos_omint[1][0],
        k=5,
    )

    assert len(resultados) == 2
    for item in resultados:
        fila_chunk = db_integracion.get(Chunk, item.chunk_id)
        assert fila_chunk is not None
        assert fila_chunk.document_id == doc_omint.id == item.document_id
        assert fila_chunk.content == item.fragmento
        assert fila_chunk.chunk_index == item.chunk_index
        doc_dueno = db_integracion.get(Document, fila_chunk.document_id)
        assert doc_dueno is not None
        assert doc_dueno.client_id == "omint"
