"""Evaluación de búsqueda vectorial sobre preguntas de Nivel 1 (M2-08).

Carga los manuales de OMINT en un cliente temporal aislado (o consulta los ya indexados
en modo solo lectura), ejecuta las preguntas de Nivel 1 de `eval/preguntas_omint.jsonl`
con el servicio real `app.services.busqueda.buscar_fragmentos` y reporta `hit@1`,
`hit@3`, `hit@5` y `MRR` (*Mean Reciprocal Rank*).

Permite variar `CHUNK_SIZE` y `CHUNK_OVERLAP` por variables de entorno o por parámetros
CLI (`--chunk-size`/`--chunk-overlap` o `--config SIZE:OVERLAP` repetible) para comparar
configuraciones (tarjeta #24) y observar la distribución de scores para el umbral (M2-09).

Uso típico (dentro del contenedor `api` contra la base local `db`):
    docker compose run --rm --no-deps \\
      -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db \\
      -v C:\\ruta\\manuales:/manuales:ro \\
      api python -m eval.busqueda --manuales /manuales

Comparación de configuraciones en una sola corrida:
    ... python -m eval.busqueda --manuales /manuales --config 500:100 --config 800:150

Modo solo lectura contra documentos ya indexados (por ejemplo `omint`):
    docker compose exec api python -m eval.busqueda --cliente omint
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Sequence
import csv
from dataclasses import dataclass
import os
from pathlib import Path
import statistics
import sys
import time
from typing import Any
import uuid

from eval.validar_preguntas import ARCHIVO_PREGUNTAS, Pregunta, es_trampa, leer_preguntas, normalizar

COLUMNAS_CSV = (
    "chunk_size",
    "chunk_overlap",
    "id",
    "rol",
    "categoria",
    "posicion",
    "reciprocal_rank",
    "hit_1",
    "hit_3",
    "hit_5",
    "evidencia_intacta",
    "mejor_score",
    "latencia_ms",
    "doc_1",
    "pagina_1",
    "score_1",
)


@dataclass(frozen=True)
class ConfiguracionChunking:
    """Par `(chunk_size, chunk_overlap)` validado con las mismas reglas que `chunker.py`."""

    chunk_size: int
    chunk_overlap: int

    def __post_init__(self) -> None:
        if isinstance(self.chunk_size, bool) or not isinstance(self.chunk_size, int) or self.chunk_size <= 0:
            raise ValueError("chunk_size debe ser un entero mayor que 0.")
        if (
            isinstance(self.chunk_overlap, bool)
            or not isinstance(self.chunk_overlap, int)
            or self.chunk_overlap < 0
            or self.chunk_overlap >= self.chunk_size
        ):
            raise ValueError("chunk_overlap debe cumplir 0 <= chunk_overlap < chunk_size.")

    @property
    def etiqueta(self) -> str:
        return f"{self.chunk_size}/{self.chunk_overlap}"


@dataclass(frozen=True)
class MetricasBusqueda:
    """Métricas agregadas de recuperación sobre preguntas de Nivel 1."""

    total: int
    aciertos_1: int
    hit_1: float
    aciertos_3: int
    hit_3: float
    aciertos_5: int
    hit_5: float
    mrr: float
    sin_acierto: int
    evidencias_cortadas: int
    k_evaluado: int


@dataclass(frozen=True)
class ResultadoPreguntaBusqueda:
    """Resultado individual de una pregunta de Nivel 1 (sin guardar texto de los manuales)."""

    pregunta_id: str
    rol: str
    categoria: str
    posicion: int | None
    reciprocal_rank: float
    evidencia_intacta: bool
    mejor_score: float
    latencia_ms: float
    doc_1: str
    pagina_1: int | None
    score_1: float | None


@dataclass(frozen=True)
class ResumenUmbralOpcional:
    """Resumen opcional de separación Nivel 1 vs Nivel 2 (para calibración M2-09)."""

    n_nivel2: int
    scores_n2_min: float
    scores_n2_med: float
    scores_n2_max: float
    mejor_umbral: float
    exactitud_balanceada_insample: float
    exactitud_balanceada_oof: float
    trampas_aciertos_oof: int
    trampas_total: int


@dataclass(frozen=True)
class ResumenEjecucion:
    """Resultado completo de evaluar una configuración (chunking o base ya indexada)."""

    config: ConfiguracionChunking | None
    chunks_por_documento: dict[str, int]
    tiempo_ingesta_s: float | None
    metricas: MetricasBusqueda
    resultados: tuple[ResultadoPreguntaBusqueda, ...]
    latencias_ms: tuple[float, ...]
    resumen_umbral: ResumenUmbralOpcional | None = None

    @property
    def total_chunks(self) -> int:
        return sum(self.chunks_por_documento.values())


def parsear_configuracion_chunking(texto: str) -> ConfiguracionChunking:
    """Parsea una configuración en formato `SIZE:OVERLAP` o `SIZE,OVERLAP`."""
    separador = ":" if ":" in texto else ","
    partes = [p.strip() for p in texto.split(separador)]
    if len(partes) != 2 or not all(partes):
        raise ValueError(
            f"Configuración inválida {texto!r}: use el formato SIZE:OVERLAP (ej. 500:100)."
        )
    try:
        chunk_size = int(partes[0])
        chunk_overlap = int(partes[1])
    except ValueError as exc:
        raise ValueError(
            f"Configuración inválida {texto!r}: SIZE y OVERLAP deben ser números enteros."
        ) from exc
    return ConfiguracionChunking(chunk_size=chunk_size, chunk_overlap=chunk_overlap)


def filtrar_preguntas_nivel1(preguntas: Sequence[Pregunta]) -> list[Pregunta]:
    """Devuelve únicamente las preguntas de Nivel 1 (con respuesta en los manuales)."""
    return [p for p in preguntas if p.get("nivel") == 1]


def documentos_requeridos(preguntas_nivel1: Sequence[Pregunta]) -> tuple[str, ...]:
    """Devuelve los nombres únicos de documentos citados en `respuestas`, en orden de aparición."""
    vistos: list[str] = []
    for pregunta in preguntas_nivel1:
        for respuesta in pregunta.get("respuestas") or []:
            doc = respuesta.get("documento")
            if isinstance(doc, str) and doc and doc not in vistos:
                vistos.append(doc)
    return tuple(vistos)


def _evidencias_normalizadas(respuestas: Sequence[dict[str, Any]]) -> tuple[str, ...]:
    evidencias: list[str] = []
    for respuesta in respuestas:
        raw = respuesta.get("evidencia")
        if isinstance(raw, str):
            norm = normalizar(raw)
            if norm:
                evidencias.append(norm)
    return tuple(evidencias)


def fragmento_contiene_evidencia(
    fragmento: str,
    respuestas: Sequence[dict[str, Any]],
) -> bool:
    """Devuelve True si el fragmento contiene alguna evidencia esperada (espacios normalizados).

    Sigue la regla de `eval/README.md`: cuenta acierto si contiene la `evidencia` de
    cualquiera de las entradas de `respuestas`, independientemente del `CHUNK_SIZE`.
    """
    evidencias = _evidencias_normalizadas(respuestas)
    if not evidencias or not fragmento:
        return False
    fragmento_norm = normalizar(fragmento)
    return any(evidencia in fragmento_norm for evidencia in evidencias)


def posicion_primer_acierto(
    fragmentos: Sequence[str],
    respuestas: Sequence[dict[str, Any]],
    k_max: int | None = None,
) -> int | None:
    """Devuelve la posición 1-based del primer fragmento que contiene una evidencia, o None."""
    evidencias = _evidencias_normalizadas(respuestas)
    if not evidencias:
        return None
    limite = len(fragmentos) if k_max is None else min(len(fragmentos), k_max)
    for indice in range(limite):
        fragmento_norm = normalizar(fragmentos[indice])
        if any(evidencia in fragmento_norm for evidencia in evidencias):
            return indice + 1
    return None


def evidencia_disponible_en_chunks(
    chunks_normalizados: Sequence[str],
    respuestas: Sequence[dict[str, Any]],
) -> bool:
    """Indica si alguna evidencia esperada quedó entera en al menos un chunk del índice."""
    evidencias = _evidencias_normalizadas(respuestas)
    if not evidencias:
        return False
    return any(
        evidencia in chunk_norm
        for chunk_norm in chunks_normalizados
        for evidencia in evidencias
    )


def calcular_metricas_busqueda(
    posiciones: Sequence[int | None],
    *,
    evidencias_intactas: Sequence[bool] | None = None,
    k_evaluado: int = 5,
) -> MetricasBusqueda:
    """Calcula `hit@1`, `hit@3`, `hit@5` y `MRR` a partir de las posiciones de primer acierto."""
    if not posiciones:
        raise ValueError("La secuencia de posiciones no puede estar vacía.")
    if isinstance(k_evaluado, bool) or not isinstance(k_evaluado, int) or k_evaluado < 5:
        raise ValueError("k_evaluado debe ser un entero mayor o igual a 5.")
    if evidencias_intactas is not None and len(evidencias_intactas) != len(posiciones):
        raise ValueError(
            f"evidencias_intactas ({len(evidencias_intactas)}) y posiciones ({len(posiciones)}) "
            "deben tener el mismo largo."
        )

    aciertos_1 = 0
    aciertos_3 = 0
    aciertos_5 = 0
    suma_rr = 0.0
    sin_acierto = 0

    for idx, pos in enumerate(posiciones):
        if pos is None:
            sin_acierto += 1
            continue
        if isinstance(pos, bool) or not isinstance(pos, int) or pos < 1:
            raise ValueError(
                f"posiciones[{idx}] inválida ({pos!r}): se esperaba None o un entero >= 1."
            )
        if pos > k_evaluado:
            sin_acierto += 1
            continue
        if pos <= 1:
            aciertos_1 += 1
        if pos <= 3:
            aciertos_3 += 1
        if pos <= 5:
            aciertos_5 += 1
        suma_rr += 1.0 / pos

    total = len(posiciones)
    evidencias_cortadas = (
        sum(1 for intacta in evidencias_intactas if not intacta)
        if evidencias_intactas is not None
        else 0
    )

    return MetricasBusqueda(
        total=total,
        aciertos_1=aciertos_1,
        hit_1=aciertos_1 / total,
        aciertos_3=aciertos_3,
        hit_3=aciertos_3 / total,
        aciertos_5=aciertos_5,
        hit_5=aciertos_5 / total,
        mrr=suma_rr / total,
        sin_acierto=sin_acierto,
        evidencias_cortadas=evidencias_cortadas,
        k_evaluado=k_evaluado,
    )


def percentil(valores: Sequence[float], p: float) -> float:
    """Percentil lineal (0.0 a 1.0) sobre una secuencia numérica."""
    ordenados = sorted(valores)
    if not ordenados:
        return 0.0
    pos = (len(ordenados) - 1) * p
    bajo = int(pos)
    alto = min(bajo + 1, len(ordenados) - 1)
    frac = pos - bajo
    return ordenados[bajo] * (1.0 - frac) + ordenados[alto] * frac


def _resolver_configuraciones(
    *,
    configs_cli: Sequence[str] | None,
    chunk_size_cli: int | None,
    chunk_overlap_cli: int | None,
    default_chunk_size: int,
    default_chunk_overlap: int,
) -> list[ConfiguracionChunking]:
    if configs_cli and (chunk_size_cli is not None or chunk_overlap_cli is not None):
        raise ValueError("No combine --config con --chunk-size ni --chunk-overlap.")
    if configs_cli:
        return [parsear_configuracion_chunking(raw) for raw in configs_cli]
    return [
        ConfiguracionChunking(
            chunk_size=chunk_size_cli if chunk_size_cli is not None else default_chunk_size,
            chunk_overlap=(
                chunk_overlap_cli if chunk_overlap_cli is not None else default_chunk_overlap
            ),
        )
    ]


def _cargar_manuales_desde_carpeta(
    carpeta_manuales: Path,
    documentos: Sequence[str],
) -> dict[str, bytes]:
    if not carpeta_manuales.is_dir():
        raise FileNotFoundError(f"La carpeta de manuales no existe: {carpeta_manuales}")
    faltantes = [doc for doc in documentos if not (carpeta_manuales / doc).is_file()]
    if faltantes:
        lista = ", ".join(faltantes)
        raise FileNotFoundError(
            f"Faltan manuales en {carpeta_manuales}: {lista}"
        )
    return {doc: (carpeta_manuales / doc).read_bytes() for doc in documentos}


def _evaluar_en_sesion(
    db: Any,
    cliente_id: str,
    preguntas_todas: Sequence[Pregunta],
    preguntas_n1: Sequence[Pregunta],
    *,
    k: int,
    config: ConfiguracionChunking | None,
    chunks_por_documento: dict[str, int],
    tiempo_ingesta_s: float | None,
    evaluar_umbral: bool,
    umbral_inicio: float,
    umbral_fin: float,
    umbral_paso: float,
) -> ResumenEjecucion:
    from sqlalchemy import select

    from app.models import Chunk, Document
    from app.services.busqueda import buscar_fragmentos

    chunks_normalizados = [
        normalizar(contenido)
        for contenido in db.scalars(
            select(Chunk.content)
            .join(Document, Chunk.document_id == Document.id)
            .where(Document.client_id == cliente_id)
        ).all()
    ]
    db.rollback()

    resultados_preguntas: list[ResultadoPreguntaBusqueda] = []
    posiciones: list[int | None] = []
    evidencias_intactas: list[bool] = []
    latencias_ms: list[float] = []
    scores_n1: list[float] = []

    for pregunta in preguntas_n1:
        t0 = time.perf_counter()
        recuperados = buscar_fragmentos(db, cliente_id, pregunta["pregunta"], k=k)
        db.rollback()
        lat_ms = (time.perf_counter() - t0) * 1000.0

        respuestas = pregunta.get("respuestas") or []
        pos = posicion_primer_acierto(
            [r.fragmento for r in recuperados],
            respuestas,
            k_max=k,
        )
        rr = (1.0 / pos) if (pos is not None and pos <= k) else 0.0
        intacta = evidencia_disponible_en_chunks(chunks_normalizados, respuestas)
        mejor_score = recuperados[0].score if recuperados else 0.0

        posiciones.append(pos)
        evidencias_intactas.append(intacta)
        latencias_ms.append(lat_ms)
        scores_n1.append(mejor_score)

        resultados_preguntas.append(
            ResultadoPreguntaBusqueda(
                pregunta_id=str(pregunta["id"]),
                rol=str(pregunta.get("rol", "")),
                categoria=str(pregunta.get("categoria", "")),
                posicion=pos,
                reciprocal_rank=rr,
                evidencia_intacta=intacta,
                mejor_score=mejor_score,
                latencia_ms=lat_ms,
                doc_1=recuperados[0].filename if recuperados else "",
                pagina_1=recuperados[0].pagina if recuperados else None,
                score_1=recuperados[0].score if recuperados else None,
            )
        )

    metricas = calcular_metricas_busqueda(
        posiciones,
        evidencias_intactas=evidencias_intactas,
        k_evaluado=k,
    )

    resumen_umbral: ResumenUmbralOpcional | None = None
    if evaluar_umbral:
        from eval.metricas import (
            barrer_umbrales,
            generar_umbrales,
            validacion_cruzada_umbral,
        )

        preguntas_n2 = [p for p in preguntas_todas if p.get("nivel") == 2]
        if preguntas_n2:
            scores_n2: list[float] = []
            for pregunta in preguntas_n2:
                recuperados = buscar_fragmentos(db, cliente_id, pregunta["pregunta"], k=k)
                db.rollback()
                scores_n2.append(recuperados[0].score if recuperados else 0.0)

            reales = [1] * len(preguntas_n1) + [2] * len(preguntas_n2)
            scores_todos = [*scores_n1, *scores_n2]
            trampas = [es_trampa(p) for p in preguntas_n1] + [es_trampa(p) for p in preguntas_n2]
            umbrales = generar_umbrales(umbral_inicio, umbral_fin, umbral_paso)
            barrido = barrer_umbrales(
                reales, scores_todos, umbrales, modo="score", es_trampa=trampas
            )
            cv = validacion_cruzada_umbral(
                reales,
                scores_todos,
                umbrales,
                modo="score",
                es_trampa=trampas,
                k_folds=5,
                semilla=42,
            )
            resumen_umbral = ResumenUmbralOpcional(
                n_nivel2=len(preguntas_n2),
                scores_n2_min=min(scores_n2),
                scores_n2_med=statistics.median(scores_n2),
                scores_n2_max=max(scores_n2),
                mejor_umbral=barrido.mejor.umbral,
                exactitud_balanceada_insample=barrido.mejor.metricas.exactitud_balanceada,
                exactitud_balanceada_oof=cv.metricas_oof.exactitud_balanceada,
                trampas_aciertos_oof=cv.metricas_oof.trampas_aciertos,
                trampas_total=cv.metricas_oof.trampas_total,
            )

    return ResumenEjecucion(
        config=config,
        chunks_por_documento=chunks_por_documento,
        tiempo_ingesta_s=tiempo_ingesta_s,
        metricas=metricas,
        resultados=tuple(resultados_preguntas),
        latencias_ms=tuple(latencias_ms),
        resumen_umbral=resumen_umbral,
    )


def _ejecutar_con_manuales(
    engine: Any,
    manuales_bytes: dict[str, bytes],
    config: ConfiguracionChunking,
    preguntas_todas: Sequence[Pregunta],
    preguntas_n1: Sequence[Pregunta],
    *,
    k: int,
    evaluar_umbral: bool,
    umbral_inicio: float,
    umbral_fin: float,
    umbral_paso: float,
) -> ResumenEjecucion:
    from sqlalchemy import delete, select
    from sqlalchemy.orm import sessionmaker

    from app.config import settings
    from app.models import Chunk, Cliente, Document
    from app.services.ingestion import ingest_pdf_document

    cliente_eval = f"eval-busqueda-{uuid.uuid4().hex[:8]}"
    session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    db = session_factory()

    chunk_size_previo = settings.chunk_size
    chunk_overlap_previo = settings.chunk_overlap
    try:
        db.add(Cliente(id=cliente_eval, nombre="Evaluación búsqueda M2-08", activo=True))
        db.commit()

        settings.chunk_size = config.chunk_size
        settings.chunk_overlap = config.chunk_overlap

        chunks_por_doc: dict[str, int] = {}
        t_ingesta_0 = time.perf_counter()
        for nombre, contenido in manuales_bytes.items():
            res = ingest_pdf_document(db, cliente_eval, nombre, contenido)
            chunks_por_doc[nombre] = res.chunks_count
        tiempo_ingesta_s = time.perf_counter() - t_ingesta_0

        return _evaluar_en_sesion(
            db,
            cliente_eval,
            preguntas_todas,
            preguntas_n1,
            k=k,
            config=config,
            chunks_por_documento=chunks_por_doc,
            tiempo_ingesta_s=tiempo_ingesta_s,
            evaluar_umbral=evaluar_umbral,
            umbral_inicio=umbral_inicio,
            umbral_fin=umbral_fin,
            umbral_paso=umbral_paso,
        )
    finally:
        settings.chunk_size = chunk_size_previo
        settings.chunk_overlap = chunk_overlap_previo
        try:
            db.rollback()
            docs_eval = select(Document.id).where(Document.client_id == cliente_eval)
            db.execute(delete(Chunk).where(Chunk.document_id.in_(docs_eval)))
            db.execute(delete(Document).where(Document.client_id == cliente_eval))
            db.execute(delete(Cliente).where(Cliente.id == cliente_eval))
            db.commit()
        finally:
            db.close()


def _ejecutar_sobre_indice_existente(
    engine: Any,
    cliente_id: str,
    preguntas_todas: Sequence[Pregunta],
    preguntas_n1: Sequence[Pregunta],
    *,
    k: int,
    evaluar_umbral: bool,
    umbral_inicio: float,
    umbral_fin: float,
    umbral_paso: float,
) -> ResumenEjecucion:
    from sqlalchemy import func, select
    from sqlalchemy.orm import sessionmaker

    from app.models import Chunk, Document

    session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    db = session_factory()
    try:
        filas = db.execute(
            select(Document.filename, func.count(Chunk.id))
            .join(Chunk, Chunk.document_id == Document.id)
            .where(Document.client_id == cliente_id)
            .group_by(Document.filename)
            .order_by(Document.filename)
        ).all()
        db.rollback()

        chunks_por_doc = {str(nombre): int(cantidad) for nombre, cantidad in filas}
        if not chunks_por_doc:
            raise RuntimeError(
                f"El cliente {cliente_id!r} no tiene fragmentos indexados en la base. "
                "Pasá --manuales <carpeta> para cargar los PDF o verificá --cliente / --database-url."
            )

        return _evaluar_en_sesion(
            db,
            cliente_id,
            preguntas_todas,
            preguntas_n1,
            k=k,
            config=None,
            chunks_por_documento=chunks_por_doc,
            tiempo_ingesta_s=None,
            evaluar_umbral=evaluar_umbral,
            umbral_inicio=umbral_inicio,
            umbral_fin=umbral_fin,
            umbral_paso=umbral_paso,
        )
    finally:
        db.close()


def _imprimir_resumen_ejecucion(resumen: ResumenEjecucion, *, mostrar_fallos: int) -> None:
    m = resumen.metricas
    titulo = (
        f"CHUNK_SIZE={resumen.config.chunk_size} | CHUNK_OVERLAP={resumen.config.chunk_overlap}"
        if resumen.config is not None
        else "Índice existente (solo lectura)"
    )
    print()
    print("=" * 78)
    print(f"Evaluación de búsqueda — {titulo}")
    print("=" * 78)

    detalle_docs = ", ".join(
        f"{doc}: {cnt} chunks" for doc, cnt in resumen.chunks_por_documento.items()
    )
    linea_ingesta = (
        f" | ingesta={resumen.tiempo_ingesta_s:.2f} s"
        if resumen.tiempo_ingesta_s is not None
        else ""
    )
    print(f"Índice: {resumen.total_chunks} chunks totales ({detalle_docs}){linea_ingesta}")
    print(f"Preguntas Nivel 1 evaluadas: {m.total} (k={m.k_evaluado})")
    print()
    print(f"  hit@1 : {m.hit_1 * 100:6.2f} % ({m.aciertos_1}/{m.total})")
    print(f"  hit@3 : {m.hit_3 * 100:6.2f} % ({m.aciertos_3}/{m.total})")
    print(f"  hit@5 : {m.hit_5 * 100:6.2f} % ({m.aciertos_5}/{m.total})")
    print(f"  MRR   : {m.mrr:6.4f} (MRR@{m.k_evaluado})")
    print(
        f"  Fallos en top-{m.k_evaluado}: {m.sin_acierto}/{m.total} "
        f"(evidencias cortadas por chunking: {m.evidencias_cortadas}/{m.total})"
    )

    scores = [r.mejor_score for r in resumen.resultados]
    scores_hit1 = [r.mejor_score for r in resumen.resultados if r.posicion == 1]
    scores_fallo = [r.mejor_score for r in resumen.resultados if r.posicion is None]
    print()
    print(
        f"Score top-1 Nivel 1: min={min(scores):.4f} p25={percentil(scores, 0.25):.4f} "
        f"med={statistics.median(scores):.4f} p75={percentil(scores, 0.75):.4f} max={max(scores):.4f}"
    )
    if scores_hit1:
        print(
            f"  Aciertos@1 (n={len(scores_hit1)}): "
            f"min={min(scores_hit1):.4f} med={statistics.median(scores_hit1):.4f} max={max(scores_hit1):.4f}"
        )
    if scores_fallo:
        print(
            f"  Fallos@{m.k_evaluado} (n={len(scores_fallo)}): "
            f"min={min(scores_fallo):.4f} med={statistics.median(scores_fallo):.4f} max={max(scores_fallo):.4f}"
        )

    print(
        f"Latencia búsqueda: prom={statistics.mean(resumen.latencias_ms):.2f} ms | "
        f"mediana={statistics.median(resumen.latencias_ms):.2f} ms | "
        f"p95={percentil(resumen.latencias_ms, 0.95):.2f} ms | "
        f"total={sum(resumen.latencias_ms) / 1000.0:.2f} s"
    )

    # Desglose por rol
    por_rol: dict[str, list[ResultadoPreguntaBusqueda]] = defaultdict(list)
    for r in resumen.resultados:
        por_rol[r.rol].append(r)
    if len(por_rol) > 1:
        print()
        print("Desglose por rol:")
        print("  Rol        |  n |  hit@1  |  hit@3  |  hit@5  |   MRR")
        print("  -----------|----|---------|---------|---------|-------")
        for rol in ("ambos", "auditor", "supervisor"):
            grupo = por_rol.get(rol)
            if not grupo:
                continue
            mg = calcular_metricas_busqueda(
                [r.posicion for r in grupo],
                evidencias_intactas=[r.evidencia_intacta for r in grupo],
                k_evaluado=m.k_evaluado,
            )
            print(
                f"  {rol:<10} | {mg.total:2d} | {mg.hit_1 * 100:6.2f}% | "
                f"{mg.hit_3 * 100:6.2f}% | {mg.hit_5 * 100:6.2f}% | {mg.mrr:6.4f}"
            )

    if resumen.resumen_umbral is not None:
        u = resumen.resumen_umbral
        print()
        print(
            f"Referencia umbral M2-09 (Nivel 1 n={m.total} vs Nivel 2 n={u.n_nivel2}):"
        )
        print(
            f"  Score top-1 Nivel 2: min={u.scores_n2_min:.4f} "
            f"med={u.scores_n2_med:.4f} max={u.scores_n2_max:.4f}"
        )
        print(
            f"  Mejor umbral in-sample={u.mejor_umbral:.3f} "
            f"(Ex. bal.={u.exactitud_balanceada_insample * 100:.2f} %) | "
            f"CV 5-fold OOF Ex. bal.={u.exactitud_balanceada_oof * 100:.2f} % "
            f"(Trampas OOF={u.trampas_aciertos_oof}/{u.trampas_total})"
        )

    fallos = [r for r in resumen.resultados if r.posicion is None]
    if fallos and mostrar_fallos > 0:
        print()
        mostrados = fallos[:mostrar_fallos]
        print(f"Preguntas sin acierto en top-{m.k_evaluado} ({len(mostrados)}/{len(fallos)}):")
        print("  ID   | Rol        | Categoría       | Score1 | Evid. en índice | Top-1 (doc:pág)")
        print("  -----|------------|-----------------|--------|-----------------|-------------------------")
        for r in mostrados:
            pag = "?" if r.pagina_1 is None else str(r.pagina_1)
            estado_evid = "sí (ranking>k)" if r.evidencia_intacta else "NO (cortada)"
            print(
                f"  {r.pregunta_id:<4} | {r.rol:<10} | {r.categoria:<15} | "
                f"{r.mejor_score:6.4f} | {estado_evid:<15} | {r.doc_1}:{pag}"
            )


def _imprimir_tabla_comparativa(resumenes: Sequence[ResumenEjecucion]) -> None:
    print()
    print("=" * 78)
    print("Comparación de configuraciones (CHUNK_SIZE / CHUNK_OVERLAP)")
    print("=" * 78)
    tiene_umbral = any(r.resumen_umbral is not None for r in resumenes)
    encabezado = (
        "Config    | Chunks |  hit@1  |  hit@3  |  hit@5  |   MRR  | Cortadas | Med.Score1 | Lat.prom"
    )
    separador = (
        "----------|--------|---------|---------|---------|--------|----------|------------|---------"
    )
    if tiene_umbral:
        encabezado += " | Umbral | OOF Bal."
        separador += "|--------|---------"
    print(encabezado)
    print(separador)
    for res in resumenes:
        etiqueta = res.config.etiqueta if res.config is not None else "existente"
        m = res.metricas
        med_s1 = statistics.median(r.mejor_score for r in res.resultados)
        lat_prom = statistics.mean(res.latencias_ms)
        linea = (
            f"{etiqueta:<9} | {res.total_chunks:6d} | {m.hit_1 * 100:6.2f}% | "
            f"{m.hit_3 * 100:6.2f}% | {m.hit_5 * 100:6.2f}% | {m.mrr:6.4f} | "
            f"{m.evidencias_cortadas:8d} | {med_s1:10.4f} | {lat_prom:6.1f}ms"
        )
        if tiene_umbral:
            if res.resumen_umbral is not None:
                u = res.resumen_umbral
                linea += f" | {u.mejor_umbral:6.3f} | {u.exactitud_balanceada_oof * 100:6.2f}%"
            else:
                linea += " |    -   |     -   "
        print(linea)


def _guardar_csv(ruta: Path, resumenes: Sequence[ResumenEjecucion]) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with ruta.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNAS_CSV, lineterminator="\n")
        writer.writeheader()
        for res in resumenes:
            cs = "" if res.config is None else str(res.config.chunk_size)
            co = "" if res.config is None else str(res.config.chunk_overlap)
            for item in res.resultados:
                pos = item.posicion
                writer.writerow(
                    {
                        "chunk_size": cs,
                        "chunk_overlap": co,
                        "id": item.pregunta_id,
                        "rol": item.rol,
                        "categoria": item.categoria,
                        "posicion": "" if pos is None else str(pos),
                        "reciprocal_rank": f"{item.reciprocal_rank:.6f}",
                        "hit_1": "1" if (pos is not None and pos <= 1) else "0",
                        "hit_3": "1" if (pos is not None and pos <= 3) else "0",
                        "hit_5": "1" if (pos is not None and pos <= 5) else "0",
                        "evidencia_intacta": "1" if item.evidencia_intacta else "0",
                        "mejor_score": f"{item.mejor_score:.6f}",
                        "latencia_ms": f"{item.latencia_ms:.2f}",
                        "doc_1": item.doc_1,
                        "pagina_1": "" if item.pagina_1 is None else str(item.pagina_1),
                        "score_1": "" if item.score_1 is None else f"{item.score_1:.6f}",
                    }
                )


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m eval.busqueda",
        description=(
            "Evalúa la búsqueda vectorial (hit@1, hit@3, hit@5 y MRR) sobre las preguntas "
            "de Nivel 1 del set de Omint."
        ),
    )
    parser.add_argument(
        "--preguntas",
        type=Path,
        default=ARCHIVO_PREGUNTAS,
        help="ruta al archivo JSONL de preguntas (por defecto eval/preguntas_omint.jsonl)",
    )
    parser.add_argument(
        "--manuales",
        type=Path,
        default=None,
        help=(
            "carpeta con los PDF de los manuales para ingestar en un cliente temporal aislado "
            "(si se omite, evalúa en modo solo lectura los documentos ya indexados de --cliente)"
        ),
    )
    parser.add_argument(
        "--cliente",
        default="omint",
        help="clienteId ya indexado en la base para modo solo lectura (sin --manuales)",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help=(
            "URL de PostgreSQL+pgvector a utilizar (por defecto EVAL_DATABASE_URL o DATABASE_URL)"
        ),
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=None,
        help="tamaño de fragmento en caracteres (sobreescribe CHUNK_SIZE; requiere --manuales)",
    )
    parser.add_argument(
        "--chunk-overlap",
        type=int,
        default=None,
        help="solapamiento entre fragmentos (sobreescribe CHUNK_OVERLAP; requiere --manuales)",
    )
    parser.add_argument(
        "--config",
        action="append",
        dest="configs",
        metavar="SIZE:OVERLAP",
        help=(
            "configuración CHUNK_SIZE:CHUNK_OVERLAP a comparar; puede repetirse "
            "(ej. --config 500:100 --config 800:150; requiere --manuales)"
        ),
    )
    parser.add_argument(
        "--k",
        type=int,
        default=5,
        help="cantidad de fragmentos recuperados por pregunta (mínimo 5; por defecto 5)",
    )
    parser.add_argument(
        "--evaluar-umbral",
        action="store_true",
        help="también consulta Nivel 2 para mostrar separación de scores y umbral (M2-09)",
    )
    parser.add_argument("--umbral-inicio", type=float, default=0.78)
    parser.add_argument("--umbral-fin", type=float, default=0.92)
    parser.add_argument("--umbral-paso", type=float, default=0.005)
    parser.add_argument(
        "--mostrar-fallos",
        type=int,
        default=20,
        help="máximo de preguntas fallidas a listar (0 para ocultar; por defecto 20)",
    )
    parser.add_argument(
        "--salida-csv",
        type=Path,
        default=None,
        help="guarda el detalle por pregunta (sin texto de manuales) en un CSV",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _construir_parser()
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if args.k < 5:
        print("Error: --k debe ser mayor o igual a 5 para calcular hit@1, hit@3 y hit@5.", file=sys.stderr)
        return 1

    if args.manuales is None and (
        args.configs or args.chunk_size is not None or args.chunk_overlap is not None
    ):
        print(
            "Error: --chunk-size, --chunk-overlap y --config requieren --manuales "
            "para re-fragmentar e ingestar los PDF.",
            file=sys.stderr,
        )
        return 1

    preguntas, errores = leer_preguntas(args.preguntas)
    if errores:
        print(f"Error al leer {args.preguntas}: {errores}", file=sys.stderr)
        return 1

    preguntas_n1 = filtrar_preguntas_nivel1(preguntas)
    if not preguntas_n1:
        print(f"Error: no hay preguntas de Nivel 1 en {args.preguntas}.", file=sys.stderr)
        return 1

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    from app import models as _models  # noqa: F401 - registra tablas en Base.metadata
    from app.config import settings
    from app.database import Base
    from app.services.embeddings import get_embedding_provider

    try:
        configs = (
            _resolver_configuraciones(
                configs_cli=args.configs,
                chunk_size_cli=args.chunk_size,
                chunk_overlap_cli=args.chunk_overlap,
                default_chunk_size=settings.chunk_size,
                default_chunk_overlap=settings.chunk_overlap,
            )
            if args.manuales is not None
            else []
        )
    except ValueError as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return 1

    manuales_bytes: dict[str, bytes] = {}
    if args.manuales is not None:
        docs_necesarios = documentos_requeridos(preguntas_n1)
        try:
            manuales_bytes = _cargar_manuales_desde_carpeta(args.manuales, docs_necesarios)
        except FileNotFoundError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    database_url = args.database_url or os.environ.get("EVAL_DATABASE_URL") or settings.database_url
    url_info = make_url(database_url)
    print(f"Base activa: {url_info.host} {url_info.port} {url_info.database}")
    print(
        f"Embeddings: provider={settings.embedding_provider} "
        f"model={settings.embedding_model} dim={settings.embedding_dimension}"
    )

    # Warm-up único del modelo de embeddings antes de medir tiempos de ingesta/búsqueda.
    t_warm_0 = time.perf_counter()
    _ = get_embedding_provider().embed_query(preguntas_n1[0]["pregunta"])
    warmup_ms = (time.perf_counter() - t_warm_0) * 1000.0
    print(f"Warm-up embeddings: {warmup_ms:.1f} ms")

    engine = create_engine(database_url, pool_pre_ping=True)
    resumenes: list[ResumenEjecucion] = []
    try:
        if args.manuales is not None:
            with engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                Base.metadata.create_all(conn)

            for config in configs:
                resumen = _ejecutar_con_manuales(
                    engine,
                    manuales_bytes,
                    config,
                    preguntas,
                    preguntas_n1,
                    k=args.k,
                    evaluar_umbral=args.evaluar_umbral,
                    umbral_inicio=args.umbral_inicio,
                    umbral_fin=args.umbral_fin,
                    umbral_paso=args.umbral_paso,
                )
                resumenes.append(resumen)
                _imprimir_resumen_ejecucion(resumen, mostrar_fallos=args.mostrar_fallos)

            if len(resumenes) > 1:
                _imprimir_tabla_comparativa(resumenes)
        else:
            resumen = _ejecutar_sobre_indice_existente(
                engine,
                args.cliente,
                preguntas,
                preguntas_n1,
                k=args.k,
                evaluar_umbral=args.evaluar_umbral,
                umbral_inicio=args.umbral_inicio,
                umbral_fin=args.umbral_fin,
                umbral_paso=args.umbral_paso,
            )
            resumenes.append(resumen)
            _imprimir_resumen_ejecucion(resumen, mostrar_fallos=args.mostrar_fallos)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    if args.salida_csv is not None:
        _guardar_csv(args.salida_csv, resumenes)
        print()
        print(f"Detalle guardado en: {args.salida_csv} ({args.salida_csv.stat().st_size} B)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
