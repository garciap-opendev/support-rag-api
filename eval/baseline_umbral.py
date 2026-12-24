"""Baseline de clasificación Nivel 1 / Nivel 2 por umbral de score vectorial (M2-11).

Corre dentro del contenedor `api` contra `rag_db` en modo solo lectura:
    docker compose exec api python -m eval.baseline_umbral

Salidas:
- `eval/resultados/baseline_umbral.csv`: métricas/metadatos sin texto de los manuales (versionable).
- `eval/resultados/fragmentos_top3.jsonl`: top 3 fragmentos (`chunks.content`) para la
  variante B de Laya (ignorado en `.gitignore`, contiene texto del cliente).
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import csv
import json
from pathlib import Path
import statistics
import sys
import time
from typing import Any

from sqlalchemy.engine import make_url

from app.config import settings
from app.database import SessionLocal
from app.services.busqueda import ResultadoBusqueda, buscar_fragmentos
from eval.metricas import (
    barrer_umbrales,
    generar_umbrales,
    validacion_cruzada_umbral,
)
from eval.validar_preguntas import ARCHIVO_PREGUNTAS, es_trampa, leer_preguntas

CARPETA_RESULTADOS = Path(__file__).with_name("resultados")
ARCHIVO_SALIDA_CSV = CARPETA_RESULTADOS / "baseline_umbral.csv"
ARCHIVO_SALIDA_FRAGMENTOS = CARPETA_RESULTADOS / "fragmentos_top3.jsonl"

COLUMNAS_CSV = (
    "id",
    "nivel",
    "motivo",
    "es_trampa",
    "mejor_score",
    "latencia_ms",
    "doc_1",
    "pagina_1",
    "chunk_index_1",
    "score_1",
    "doc_2",
    "pagina_2",
    "chunk_index_2",
    "score_2",
    "doc_3",
    "pagina_3",
    "chunk_index_3",
    "score_3",
)


def _percentil(valores: Sequence[float], p: float) -> float:
    ordenados = sorted(valores)
    if not ordenados:
        return 0.0
    pos = (len(ordenados) - 1) * p
    bajo = int(pos)
    alto = min(bajo + 1, len(ordenados) - 1)
    frac = pos - bajo
    return ordenados[bajo] * (1.0 - frac) + ordenados[alto] * frac


def _fila_csv(
    pregunta: dict[str, Any],
    resultados: Sequence[ResultadoBusqueda],
    latencia_ms: float,
) -> dict[str, Any]:
    mejor_score = resultados[0].score if resultados else 0.0
    fila: dict[str, Any] = {
        "id": pregunta["id"],
        "nivel": pregunta["nivel"],
        "motivo": pregunta.get("motivo") or "",
        "es_trampa": "1" if es_trampa(pregunta) else "0",
        "mejor_score": f"{mejor_score:.6f}",
        "latencia_ms": f"{latencia_ms:.2f}",
    }
    for idx in range(3):
        n = idx + 1
        if idx < len(resultados):
            r = resultados[idx]
            fila[f"doc_{n}"] = r.filename
            fila[f"pagina_{n}"] = "" if r.pagina is None else str(r.pagina)
            fila[f"chunk_index_{n}"] = str(r.chunk_index)
            fila[f"score_{n}"] = f"{r.score:.6f}"
        else:
            fila[f"doc_{n}"] = ""
            fila[f"pagina_{n}"] = ""
            fila[f"chunk_index_{n}"] = ""
            fila[f"score_{n}"] = ""
    return fila


def _registro_fragmentos(
    pregunta: dict[str, Any],
    resultados: Sequence[ResultadoBusqueda],
) -> dict[str, Any]:
    mejor_score = resultados[0].score if resultados else 0.0
    return {
        "id": pregunta["id"],
        "pregunta": pregunta["pregunta"],
        "nivel": pregunta["nivel"],
        "motivo": pregunta.get("motivo"),
        "es_trampa": es_trampa(pregunta),
        "mejor_score": round(mejor_score, 6),
        "fragmentos": [
            {
                "filename": r.filename,
                "pagina": r.pagina,
                "chunk_index": r.chunk_index,
                "score": round(r.score, 6),
                "content": r.fragmento,
            }
            for r in resultados[:3]
        ],
    }


def _imprimir_resumen_entorno() -> None:
    url = make_url(settings.database_url)
    print(f"Base activa: {url.host} {url.port} {url.database}")
    print(
        f"Embeddings: provider={settings.embedding_provider} "
        f"model={settings.embedding_model} dim={settings.embedding_dimension}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.baseline_umbral",
        description="Evalúa el baseline por umbral de similitud vectorial sobre el set de Omint.",
    )
    parser.add_argument("--preguntas", type=Path, default=ARCHIVO_PREGUNTAS)
    parser.add_argument("--salida-csv", type=Path, default=ARCHIVO_SALIDA_CSV)
    parser.add_argument("--salida-fragmentos", type=Path, default=ARCHIVO_SALIDA_FRAGMENTOS)
    parser.add_argument("--cliente", default="omint")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--umbral-inicio", type=float, default=0.78)
    parser.add_argument("--umbral-fin", type=float, default=0.92)
    parser.add_argument("--umbral-paso", type=float, default=0.005)
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    _imprimir_resumen_entorno()

    preguntas, errores = leer_preguntas(args.preguntas)
    if errores:
        print(f"Error al leer {args.preguntas}: {errores}", file=sys.stderr)
        return 1

    args.salida_csv.parent.mkdir(parents=True, exist_ok=True)
    args.salida_fragmentos.parent.mkdir(parents=True, exist_ok=True)

    filas_csv: list[dict[str, Any]] = []
    registros_frag: list[dict[str, Any]] = []
    reales: list[int] = []
    scores: list[float] = []
    trampas: list[bool] = []
    latencias_ms: list[float] = []

    db = SessionLocal()
    try:
        # Warm-up para cargar el modelo de embeddings antes de medir latencias por consulta.
        t_warm_0 = time.perf_counter()
        _ = buscar_fragmentos(db, args.cliente, preguntas[0]["pregunta"], k=args.k)
        db.rollback()
        warmup_ms = (time.perf_counter() - t_warm_0) * 1000.0

        for pregunta in preguntas:
            t0 = time.perf_counter()
            resultados = buscar_fragmentos(db, args.cliente, pregunta["pregunta"], k=args.k)
            db.rollback()
            lat_ms = (time.perf_counter() - t0) * 1000.0

            mejor = resultados[0].score if resultados else 0.0
            filas_csv.append(_fila_csv(pregunta, resultados, lat_ms))
            registros_frag.append(_registro_fragmentos(pregunta, resultados))
            reales.append(int(pregunta["nivel"]))
            scores.append(mejor)
            trampas.append(es_trampa(pregunta))
            latencias_ms.append(lat_ms)
    finally:
        db.close()

    with args.salida_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNAS_CSV, lineterminator="\n")
        writer.writeheader()
        writer.writerows(filas_csv)

    with args.salida_fragmentos.open("w", encoding="utf-8", newline="\n") as fh:
        for reg in registros_frag:
            fh.write(json.dumps(reg, ensure_ascii=False) + "\n")

    scores_n1 = [s for s, n in zip(scores, reales) if n == 1]
    scores_n2 = [s for s, n in zip(scores, reales) if n == 2]
    scores_trampa = [s for s, t in zip(scores, trampas) if t]

    print()
    print(f"Preguntas evaluadas: {len(preguntas)} (Nivel 1: {len(scores_n1)}, Nivel 2: {len(scores_n2)}, Trampas: {len(scores_trampa)})")
    print(f"Salidas: {args.salida_csv} ({args.salida_csv.stat().st_size} B) | {args.salida_fragmentos} ({args.salida_fragmentos.stat().st_size} B)")
    print(
        f"Latencia búsqueda (warm-up={warmup_ms:.1f} ms): "
        f"prom={statistics.mean(latencias_ms):.2f} ms | "
        f"mediana={statistics.median(latencias_ms):.2f} ms | "
        f"p95={_percentil(latencias_ms, 0.95):.2f} ms | "
        f"total={sum(latencias_ms) / 1000.0:.2f} s"
    )
    print(
        f"Score Nivel 1: min={min(scores_n1):.4f} p25={_percentil(scores_n1, 0.25):.4f} "
        f"med={statistics.median(scores_n1):.4f} p75={_percentil(scores_n1, 0.75):.4f} max={max(scores_n1):.4f}"
    )
    print(
        f"Score Nivel 2: min={min(scores_n2):.4f} p25={_percentil(scores_n2, 0.25):.4f} "
        f"med={statistics.median(scores_n2):.4f} p75={_percentil(scores_n2, 0.75):.4f} max={max(scores_n2):.4f}"
    )
    if scores_trampa:
        print(
            f"Score Trampas: min={min(scores_trampa):.4f} med={statistics.median(scores_trampa):.4f} max={max(scores_trampa):.4f}"
        )

    umbrales = generar_umbrales(args.umbral_inicio, args.umbral_fin, args.umbral_paso)
    barrido = barrer_umbrales(reales, scores, umbrales, modo="score", es_trampa=trampas)
    cv = validacion_cruzada_umbral(
        reales, scores, umbrales, modo="score", es_trampa=trampas, k_folds=args.folds, semilla=42
    )

    m = barrido.mejor.metricas
    print()
    print(f"Mejor umbral (in-sample, por exactitud balanceada): {barrido.mejor.umbral:.3f}")
    print(
        f"  Exactitud={m.exactitud:.4f} | Ex. balanceada={m.exactitud_balanceada:.4f} | "
        f"Prec N2={m.precision_n2:.4f} | Rec N2={m.recall_n2:.4f} | F1 N2={m.f1_n2:.4f} | "
        f"Trampas={m.trampas_aciertos}/{m.trampas_total}"
    )
    print(
        f"  Matriz confusión (pos=N2): TP={m.matriz.tp} TN={m.matriz.tn} FP={m.matriz.fp} FN={m.matriz.fn}"
    )

    m_cv = cv.metricas_oof
    print()
    print(f"Validación cruzada estratificada ({cv.k_folds} folds, semilla={cv.semilla}):")
    print(f"  Umbrales por fold: {[round(u, 3) for u in cv.umbrales_por_fold]}")
    print(
        f"  OOF: Exactitud={m_cv.exactitud:.4f} | Ex. balanceada={m_cv.exactitud_balanceada:.4f} | "
        f"Prec N2={m_cv.precision_n2:.4f} | Rec N2={m_cv.recall_n2:.4f} | F1 N2={m_cv.f1_n2:.4f} | "
        f"Trampas={m_cv.trampas_aciertos}/{m_cv.trampas_total}"
    )
    print(
        f"  Matriz OOF (pos=N2): TP={m_cv.matriz.tp} TN={m_cv.matriz.tn} FP={m_cv.matriz.fp} FN={m_cv.matriz.fn}"
    )

    print()
    print("Barrido de umbrales (score < umbral => Nivel 2):")
    print("Umbral |  Exac  | Ex.Bal | PrecN2 |  RecN2 |  F1_N2 | Trampas | TP/TN/FP/FN")
    print("-------|--------|--------|--------|--------|--------|---------|------------")
    for p in barrido.puntos:
        pm = p.metricas
        marca = " *" if p.umbral == barrido.mejor.umbral else ""
        print(
            f"{p.umbral:6.3f} | {pm.exactitud:6.4f} | {pm.exactitud_balanceada:6.4f} | "
            f"{pm.precision_n2:6.4f} | {pm.recall_n2:6.4f} | {pm.f1_n2:6.4f} | "
            f"{pm.trampas_aciertos:2d}/{pm.trampas_total:<4d} | "
            f"{pm.matriz.tp:2d}/{pm.matriz.tn:2d}/{pm.matriz.fp:2d}/{pm.matriz.fn:2d}{marca}"
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
