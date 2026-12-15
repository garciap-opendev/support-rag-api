"""Comparativa umbral vectorial (0.865) vs. Laya sin entrenar sobre los 145 casos funcionales (Paso 2).

Corre en CPU usando el entorno aislado de Laya (`C:\\dev\\venv-laya`), sin base de datos
ni búsquedas nuevas (lee `eval/resultados/fragmentos_casos.jsonl`):
    $env:USE_TF="0"; $env:HF_HUB_DISABLE_XET="1"; $env:HF_HUB_OFFLINE="1"
    C:\\dev\\venv-laya\\Scripts\\python -m eval.comparativa

Las funciones puras (carga de fragmentos, detección de pares F015–F020, evaluación
de umbral fijo, validación cruzada 5-fold agrupada out-of-fold y tabla por categoría)
no importan `laya` y se prueban en `tests/test_comparativa.py`.
"""

from __future__ import annotations

import os

# Evita cuelgues conocidos de TensorFlow / hf_xet en Windows antes de importar laya.
os.environ.setdefault("USE_TF", "0")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import argparse
from collections.abc import Mapping, Sequence
import csv
from dataclasses import dataclass
import json
from pathlib import Path
import platform
import random
import statistics
import sys
import time
from typing import Any

from eval.casos_oro import CARPETA_RESULTADOS, CATEGORIAS, CasoOro, cargar_todos_los_casos
from eval.metricas import (
    MetricasClasificacion,
    ModoUmbral,
    barrer_umbrales,
    calcular_metricas,
    clasificar_por_probabilidad,
    clasificar_por_score,
    generar_umbrales,
)
from eval.spike_laya import (
    BYTES_POR_MB,
    MODELO_HF,
    PREGUNTAS_B_ES as PREGUNTAS_LAYA,
    SUBCARPETA_HF,
    construir_estado,
    memoria_proceso_mb,
)

ARCHIVO_FRAGMENTOS_CASOS = CARPETA_RESULTADOS / "fragmentos_casos.jsonl"
ARCHIVO_COMPARATIVA_CSV = CARPETA_RESULTADOS / "comparativa.csv"

UMBRAL_FIJO = 0.865
SEMILLA_DEFECTO = 42
FOLDS_CV_DEFECTO = 5

METODOS = (
    "umbral_0865",
    "laya",
)

COLUMNAS_COMPARATIVA_CSV = (
    "id",
    "categoria",
    "espera_evidencia",
    *METODOS,
)


@dataclass(frozen=True)
class CasoFragmentos:
    """Caso funcional cargado desde `eval/resultados/fragmentos_casos.jsonl`."""

    id: str
    pregunta: str
    categoria: str
    espera_evidencia: bool
    best_score: float | None
    fuente_en_topk: bool | None
    fragmentos: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class ResultadoMetodo:
    """Evaluación de un método con umbral fijo sobre el conjunto completo de casos."""

    codigo: str
    umbral: float
    predichos: tuple[int, ...]
    metricas: MetricasClasificacion


@dataclass(frozen=True)
class ResultadoCVAgrupada:
    """Evaluación out-of-fold estratificada con pares agrupados sobre todos los casos."""

    k_folds: int
    semilla: int
    umbrales_por_fold: tuple[float, ...]
    folds: tuple[tuple[int, ...], ...]
    predichos_oof: tuple[int, ...]
    metricas_oof: MetricasClasificacion


@dataclass(frozen=True)
class FilaCategoria:
    """Aciertos y porcentaje de acierto por categoría para cada método."""

    categoria: str
    casos: int
    aciertos: Mapping[str, int]
    porcentajes: Mapping[str, float]


# --- Conversión entre espera_evidencia y convención Nivel 1 / Nivel 2 ------------------------


def nivel_desde_evidencia(espera_evidencia: bool) -> int:
    """Convierte booleano de evidencia a convención de `eval/metricas.py` (pos=2 falta evidencia)."""
    return 1 if espera_evidencia else 2


def evidencia_desde_nivel(nivel: int) -> bool:
    """Convierte Nivel 1/2 a `sufficient_evidence` (True=evidencia, False=falta evidencia)."""
    if nivel == 1:
        return True
    if nivel == 2:
        return False
    raise ValueError(f"Nivel inválido ({nivel!r}): se esperaba 1 o 2.")


def score_seguro(best_score: float | None) -> float:
    """Reemplaza `None` (sin fragmentos) por -1.0 para que quede siempre bajo cualquier umbral."""
    return -1.0 if best_score is None else float(best_score)


# --- Lectura de fragmentos y detección de pares F015–F020 ------------------------------------


def cargar_fragmentos_casos(ruta: Path = ARCHIVO_FRAGMENTOS_CASOS) -> list[CasoFragmentos]:
    """Lee `eval/resultados/fragmentos_casos.jsonl` sin volver a consultar la base."""
    if not ruta.is_file():
        raise FileNotFoundError(
            f"No se encontró {ruta}. Corré primero el Paso 1 en Docker: "
            "python -m eval.comparativa_fragmentos --manuales /manuales"
        )

    casos: list[CasoFragmentos] = []
    with ruta.open("r", encoding="utf-8") as fh:
        for num, linea in enumerate(fh, start=1):
            if not linea.strip():
                continue
            dato = json.loads(linea)
            if not isinstance(dato, dict):
                raise ValueError(f"{ruta} línea {num}: se esperaba un objeto JSON.")
            best = dato.get("best_score")
            casos.append(
                CasoFragmentos(
                    id=str(dato["id"]),
                    pregunta=str(dato["pregunta"]),
                    categoria=str(dato["categoria"]),
                    espera_evidencia=bool(dato["espera_evidencia"]),
                    best_score=None if best is None else float(best),
                    fuente_en_topk=dato.get("fuente_en_topk"),
                    fragmentos=tuple(dato.get("fragmentos") or ()),
                )
            )
    if not casos:
        raise ValueError(f"{ruta} no contiene ningún caso.")
    return casos


def detectar_pares_ruido(casos: Sequence[CasoOro]) -> dict[str, str]:
    """Empareja cada caso `mezclada_con_ruido` con su pregunta `respondible` de M2-07 por evidencia."""
    evidencias_respondibles: dict[str, set[tuple[str, str]]] = {
        caso.id: {(f.documento, f.evidencia) for f in caso.fuentes}
        for caso in casos
        if caso.categoria == "respondible"
    }

    pares: dict[str, str] = {}
    for caso in casos:
        if caso.categoria != "mezclada_con_ruido":
            continue
        evidencias_caso = {(f.documento, f.evidencia) for f in caso.fuentes}
        if not evidencias_caso:
            raise ValueError(f"{caso.id}: no tiene fuentes para emparejar con M2-07.")

        coincidencias = [
            pid
            for pid, evs in evidencias_respondibles.items()
            if evidencias_caso & evs
        ]
        if len(coincidencias) != 1:
            raise ValueError(
                f"{caso.id}: se esperaba exactamente 1 pregunta M2-07 coincidente por evidencia, "
                f"se encontraron {coincidencias}."
            )
        pares[caso.id] = coincidencias[0]
    return pares


# --- Evaluación de umbral fijo y validación cruzada 5-fold agrupada --------------------------


def _clasificar_por_modo(
    valores: Sequence[float],
    umbral: float,
    modo: ModoUmbral,
) -> list[int]:
    if modo == "score":
        return clasificar_por_score(valores, umbral)
    if modo == "probabilidad":
        return clasificar_por_probabilidad(valores, umbral)
    raise ValueError(f"Modo no soportado: {modo!r}.")


def evaluar_umbral_fijo(
    codigo: str,
    reales: Sequence[int],
    valores: Sequence[float],
    umbral: float,
    *,
    modo: ModoUmbral,
) -> ResultadoMetodo:
    """Evalúa un umbral fijo directamente sobre todos los casos (sin ajuste)."""
    pred = _clasificar_por_modo(valores, umbral, modo)
    metricas = calcular_metricas(reales, pred)
    return ResultadoMetodo(
        codigo=codigo,
        umbral=umbral,
        predichos=tuple(pred),
        metricas=metricas,
    )


def asignar_folds_agrupados(
    casos: Sequence[CasoFragmentos | CasoOro],
    pares_ruido: Mapping[str, str],
    *,
    k_folds: int = FOLDS_CV_DEFECTO,
    semilla: int = SEMILLA_DEFECTO,
) -> tuple[tuple[int, ...], ...]:
    """Reparte índices en k folds estratificados manteniendo juntos los pares ruido/origen."""
    if isinstance(k_folds, bool) or not isinstance(k_folds, int) or k_folds < 2:
        raise ValueError("k_folds debe ser un entero >= 2.")
    if len(casos) < k_folds:
        raise ValueError(f"Se necesitan al menos {k_folds} casos para {k_folds} folds.")

    indice_por_id = {c.id: idx for idx, c in enumerate(casos)}
    if len(indice_por_id) != len(casos):
        raise ValueError("Hay ids repetidos en la lista de casos.")

    for id_ruido, id_origen in pares_ruido.items():
        if id_ruido not in indice_por_id or id_origen not in indice_por_id:
            raise ValueError(
                f"El par ({id_ruido!r}, {id_origen!r}) refiere a un id inexistente en los casos."
            )

    rng = random.Random(semilla)
    folds: list[list[int]] = [[] for _ in range(k_folds)]
    asignados: set[int] = set()

    # Asigna cada par como una unidad indivisible al fold más liviano.
    pares_ordenados = sorted(pares_ruido.items())
    rng.shuffle(pares_ordenados)
    for id_ruido, id_origen in pares_ordenados:
        idx_r = indice_por_id[id_ruido]
        idx_o = indice_por_id[id_origen]
        destino = min(range(k_folds), key=lambda f: (len(folds[f]), f))
        folds[destino].extend((idx_r, idx_o))
        asignados.add(idx_r)
        asignados.add(idx_o)

    # Estratifica el resto por (categoría, espera_evidencia).
    categorias_presentes = {c.categoria for c in casos}
    orden_categorias = [c for c in CATEGORIAS if c in categorias_presentes] + sorted(
        categorias_presentes - set(CATEGORIAS)
    )
    for cat in orden_categorias:
        for espera in (True, False):
            idxs = [
                i
                for i, c in enumerate(casos)
                if c.categoria == cat and c.espera_evidencia is espera and i not in asignados
            ]
            if not idxs:
                continue
            rng.shuffle(idxs)
            for idx in idxs:
                destino = min(range(k_folds), key=lambda f: (len(folds[f]), f))
                folds[destino].append(idx)
                asignados.add(idx)

    return tuple(tuple(sorted(fold)) for fold in folds)


def validacion_cruzada_agrupada(
    casos: Sequence[CasoFragmentos | CasoOro],
    valores: Sequence[float],
    umbrales: Sequence[float],
    *,
    modo: ModoUmbral,
    pares_ruido: Mapping[str, str],
    k_folds: int = FOLDS_CV_DEFECTO,
    semilla: int = SEMILLA_DEFECTO,
) -> ResultadoCVAgrupada:
    """CV k-fold estratificada por categoría/clase manteniendo juntos los pares ruido/origen."""
    if isinstance(k_folds, bool) or not isinstance(k_folds, int) or k_folds < 2:
        raise ValueError("k_folds debe ser un entero >= 2.")
    if len(casos) != len(valores):
        raise ValueError(
            f"casos ({len(casos)}) y valores ({len(valores)}) deben tener el mismo largo."
        )
    if not umbrales:
        raise ValueError("La lista de umbrales no puede estar vacía.")

    folds = asignar_folds_agrupados(
        casos,
        pares_ruido,
        k_folds=k_folds,
        semilla=semilla,
    )
    reales = [nivel_desde_evidencia(c.espera_evidencia) for c in casos]

    predichos_oof = [0] * len(casos)
    umbrales_fold: list[float] = []

    for fold_val in range(k_folds):
        val_idx = folds[fold_val]
        val_set = set(val_idx)
        train_idx = [i for i in range(len(casos)) if i not in val_set]

        barrido = barrer_umbrales(
            [reales[i] for i in train_idx],
            [valores[i] for i in train_idx],
            umbrales,
            modo=modo,
        )
        umbral_elegido = barrido.mejor.umbral
        umbrales_fold.append(umbral_elegido)

        val_preds = _clasificar_por_modo([valores[i] for i in val_idx], umbral_elegido, modo)
        for idx, pred in zip(val_idx, val_preds):
            predichos_oof[idx] = pred

    metricas_oof = calcular_metricas(reales, predichos_oof)
    return ResultadoCVAgrupada(
        k_folds=k_folds,
        semilla=semilla,
        umbrales_por_fold=tuple(umbrales_fold),
        folds=folds,
        predichos_oof=tuple(predichos_oof),
        metricas_oof=metricas_oof,
    )


# --- Tabla por categoría y guardado de CSV ---------------------------------------------------


def calcular_tabla_por_categoria(
    casos: Sequence[CasoFragmentos | CasoOro],
    predicciones_por_metodo: Mapping[str, Sequence[int]],
) -> list[FilaCategoria]:
    """Calcula aciertos y % de acierto por categoría para cada método."""
    for metodo, preds in predicciones_por_metodo.items():
        if len(preds) != len(casos):
            raise ValueError(
                f"El método {metodo!r} tiene {len(preds)} predicciones para {len(casos)} casos."
            )

    reales = [nivel_desde_evidencia(c.espera_evidencia) for c in casos]
    categorias_presentes = {c.categoria for c in casos}
    orden = [c for c in CATEGORIAS if c in categorias_presentes] + sorted(
        categorias_presentes - set(CATEGORIAS)
    )

    filas: list[FilaCategoria] = []
    for cat in orden:
        idxs = [i for i, c in enumerate(casos) if c.categoria == cat]
        aciertos: dict[str, int] = {}
        porcentajes: dict[str, float] = {}
        for metodo, preds in predicciones_por_metodo.items():
            ok = sum(1 for i in idxs if preds[i] == reales[i])
            aciertos[metodo] = ok
            porcentajes[metodo] = (ok / len(idxs) * 100.0) if idxs else 0.0
        filas.append(
            FilaCategoria(
                categoria=cat,
                casos=len(idxs),
                aciertos=aciertos,
                porcentajes=porcentajes,
            )
        )
    return filas


def calcular_tasa_fuente_topk(casos: Sequence[CasoFragmentos]) -> tuple[int, int, float]:
    """Devuelve (con_fuente, total_con_respuesta, porcentaje) sobre los casos que esperan evidencia."""
    con_respuesta = [c for c in casos if c.espera_evidencia]
    if not con_respuesta:
        return (0, 0, 0.0)
    con_fuente = sum(1 for c in con_respuesta if c.fuente_en_topk is True)
    return (con_fuente, len(con_respuesta), con_fuente / len(con_respuesta) * 100.0)


def guardar_comparativa_csv(
    ruta: Path,
    casos: Sequence[CasoFragmentos | CasoOro],
    predicciones_por_metodo: Mapping[str, Sequence[int]],
) -> None:
    """Guarda una fila por caso sin texto de los manuales (`true`=evidencia, `false`=falta)."""
    for metodo in METODOS:
        preds = predicciones_por_metodo[metodo]
        if len(preds) != len(casos):
            raise ValueError(
                f"El método {metodo!r} tiene {len(preds)} predicciones para {len(casos)} casos."
            )

    ruta.parent.mkdir(parents=True, exist_ok=True)
    with ruta.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNAS_COMPARATIVA_CSV, lineterminator="\n")
        writer.writeheader()
        for idx, caso in enumerate(casos):
            fila: dict[str, str] = {
                "id": caso.id,
                "categoria": caso.categoria,
                "espera_evidencia": "true" if caso.espera_evidencia else "false",
            }
            for metodo in METODOS:
                evidencia_pred = evidencia_desde_nivel(predicciones_por_metodo[metodo][idx])
                fila[metodo] = "true" if evidencia_pred else "false"
            writer.writerow(fila)


# --- Inferencia con Laya y mediciones de hardware --------------------------------------------


def _adaptar_fragmentos_para_laya(
    fragmentos: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Adapta los fragmentos de `fragmentos_casos.jsonl` al formato de `spike_laya.construir_estado`."""
    return [
        {
            "filename": frag.get("documento", ""),
            "pagina": frag.get("pagina"),
            "content": frag.get("texto", ""),
        }
        for frag in fragmentos[:3]
    ]


def tamano_checkpoint_mb(
    repo_id: str = MODELO_HF,
    subfolder: str = SUBCARPETA_HF,
) -> float:
    """Mide en disco el tamaño real (MB binarios) de los archivos del checkpoint en caché HF."""
    from huggingface_hub import snapshot_download

    raiz = Path(
        snapshot_download(
            repo_id=repo_id,
            allow_patterns=[f"{subfolder}/*"],
            local_files_only=True,
        )
    )
    carpeta = raiz / subfolder
    if not carpeta.is_dir():
        return 0.0

    vistos: set[Path] = set()
    total_bytes = 0
    for ruta in carpeta.rglob("*"):
        if not ruta.is_file():
            continue
        real = ruta.resolve()
        if real in vistos:
            continue
        vistos.add(real)
        total_bytes += real.stat().st_size
    return total_bytes / BYTES_POR_MB


def _inferir_laya(
    agent: Any,
    casos: Sequence[CasoFragmentos],
) -> tuple[list[float], list[float], int]:
    """Ejecuta Laya (pregunta + top 3 fragmentos en español) sobre todos los casos."""
    probs_ticket: list[float] = []
    latencias_ms: list[float] = []
    truncados = 0

    for caso in casos:
        frags = _adaptar_fragmentos_para_laya(caso.fragmentos)
        estado = construir_estado(caso.pregunta, "es", frags)

        t0 = time.perf_counter()
        res = agent.predict(estado, PREGUNTAS_LAYA)
        lat_ms = (time.perf_counter() - t0) * 1000.0

        usage = res.get("usage") or {}
        if usage.get("truncated"):
            truncados += 1

        p_ticket = float(res["answers"]["nivel"]["probabilities"]["ticket"])
        probs_ticket.append(p_ticket)
        latencias_ms.append(lat_ms)

    return probs_ticket, latencias_ms, truncados


def _medir_latencia_umbral_ms(scores: Sequence[float], umbral: float) -> float:
    """Mide la mediana de tiempo extra (ms) de decidir por umbral sobre un score ya calculado."""
    muestras_ms: list[float] = []
    for sc in scores:
        t0 = time.perf_counter()
        _ = 2 if sc < umbral else 1
        muestras_ms.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(muestras_ms) if muestras_ms else 0.0


def _formato_pct(valor: float) -> str:
    return f"{valor * 100.0:.1f}%"


def _resumen_metricas_dict(m: MetricasClasificacion) -> dict[str, Any]:
    return {
        "total": m.total,
        "exactitud": round(m.exactitud, 6),
        "exactitud_balanceada": round(m.exactitud_balanceada, 6),
        "recall_falta_evidencia": round(m.recall_n2, 6),
        "precision_falta_evidencia": round(m.precision_n2, 6),
        "f1_falta_evidencia": round(m.f1_n2, 6),
        "recall_evidencia": round(m.recall_n1, 6),
        "matriz": {
            "tp": m.matriz.tp,
            "tn": m.matriz.tn,
            "fp": m.matriz.fp,
            "fn": m.matriz.fn,
        },
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.comparativa",
        description="Compara umbral vectorial (0.865) vs. Laya sobre los 145 casos funcionales.",
    )
    parser.add_argument("--fragmentos", type=Path, default=ARCHIVO_FRAGMENTOS_CASOS)
    parser.add_argument("--salida-csv", type=Path, default=ARCHIVO_COMPARATIVA_CSV)
    parser.add_argument(
        "--salida-resumen-json",
        type=Path,
        default=None,
        help="ruta opcional para guardar el resumen numérico completo en JSON (sin texto de manuales)",
    )
    parser.add_argument("--umbral-fijo", type=float, default=UMBRAL_FIJO)
    parser.add_argument("--umbral-prob-inicio", type=float, default=0.05)
    parser.add_argument("--umbral-prob-fin", type=float, default=0.95)
    parser.add_argument("--umbral-prob-paso", type=float, default=0.05)
    parser.add_argument("--semilla", type=int, default=SEMILLA_DEFECTO)
    parser.add_argument("--folds", type=int, default=FOLDS_CV_DEFECTO)
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    rss_base, pico_base = memoria_proceso_mb()
    print(f"Entorno: Python {platform.python_version()} | {platform.platform()} | CPU={platform.processor()}")
    print(f"RAM base antes de Laya: actual={rss_base:.1f} MB | pico={pico_base:.1f} MB")

    casos = cargar_fragmentos_casos(args.fragmentos)
    casos_oro = cargar_todos_los_casos()
    pares_ruido = detectar_pares_ruido(casos_oro)

    reales = [nivel_desde_evidencia(c.espera_evidencia) for c in casos]
    scores = [score_seguro(c.best_score) for c in casos]
    n_ev = sum(1 for r in reales if r == 1)
    n_falta = sum(1 for r in reales if r == 2)
    print(
        f"Casos cargados: {len(casos)} (evidencia={n_ev}, falta={n_falta}) | "
        f"Pares ruido->M2-07 verificados: {pares_ruido}"
    )

    # Método por umbral fijo (antes de cargar Laya para aislar RAM base).
    res_umbral_fijo = evaluar_umbral_fijo(
        "umbral_0865", reales, scores, args.umbral_fijo, modo="score"
    )
    lat_umbral_fijo_ms = _medir_latencia_umbral_ms(scores, args.umbral_fijo)

    # Carga e inferencia de Laya (pregunta + top 3 fragmentos en español).
    import laya

    t_load_0 = time.perf_counter()
    agent = laya.load(MODELO_HF, subfolder=SUBCARPETA_HF, device="cpu", vegaml=False)
    load_s = time.perf_counter() - t_load_0
    rss_carga, pico_carga = memoria_proceso_mb()
    modelo_mb = tamano_checkpoint_mb(MODELO_HF, SUBCARPETA_HF)
    print(
        f"Laya cargado en {load_s:.2f} s | Tamaño checkpoint={modelo_mb:.2f} MB | "
        f"RAM tras carga={rss_carga:.1f} MB (delta={rss_carga - rss_base:+.1f} MB, pico={pico_carga:.1f} MB)"
    )

    # Warm-up (descartado de la medición de latencias).
    _ = agent.predict(
        construir_estado(
            casos[0].pregunta,
            "es",
            _adaptar_fragmentos_para_laya(casos[0].fragmentos),
        ),
        PREGUNTAS_LAYA,
    )

    print("Corriendo Laya (pregunta + top 3 fragmentos)...")
    probs_laya, lats_laya, truncados_laya = _inferir_laya(agent, casos)
    rss_laya, pico_laya = memoria_proceso_mb()
    lat_laya_med = statistics.median(lats_laya)
    print(
        f"Laya listo: mediana={lat_laya_med:.1f} ms | "
        f"truncados={truncados_laya}/{len(casos)} | "
        f"RAM={rss_laya:.1f} MB (delta={rss_laya - rss_base:+.1f} MB, pico={pico_laya:.1f} MB)"
    )

    umbrales_prob = generar_umbrales(
        args.umbral_prob_inicio, args.umbral_prob_fin, args.umbral_prob_paso
    )
    cv_laya = validacion_cruzada_agrupada(
        casos,
        probs_laya,
        umbrales_prob,
        modo="probabilidad",
        pares_ruido=pares_ruido,
        k_folds=args.folds,
        semilla=args.semilla,
    )

    predicciones = {
        "umbral_0865": res_umbral_fijo.predichos,
        "laya": cv_laya.predichos_oof,
    }
    guardar_comparativa_csv(args.salida_csv, casos, predicciones)

    tabla_cat = calcular_tabla_por_categoria(casos, predicciones)
    fuente_todos = calcular_tasa_fuente_topk(casos)

    print()
    print(f"=== RESULTADOS SOBRE LOS {len(casos)} CASOS (CV {args.folds}-fold OOF para Laya, semilla={args.semilla}) ===")
    m_u = res_umbral_fijo.metricas
    print(
        f"  {'umbral_0865':<14} (fijo u={res_umbral_fijo.umbral:.3f}) | "
        f"ExBal={_formato_pct(m_u.exactitud_balanceada):>6} | "
        f"RecFalta={_formato_pct(m_u.recall_n2):>6} | PrecFalta={_formato_pct(m_u.precision_n2):>6} | "
        f"Exac={_formato_pct(m_u.exactitud):>6} | "
        f"TP={m_u.matriz.tp} TN={m_u.matriz.tn} FP={m_u.matriz.fp} FN={m_u.matriz.fn}"
    )
    m_l = cv_laya.metricas_oof
    print(
        f"  {'laya':<14} (OOF u={[round(u, 3) for u in cv_laya.umbrales_por_fold]}) | "
        f"ExBal={_formato_pct(m_l.exactitud_balanceada):>6} | "
        f"RecFalta={_formato_pct(m_l.recall_n2):>6} | PrecFalta={_formato_pct(m_l.precision_n2):>6} | "
        f"Exac={_formato_pct(m_l.exactitud):>6} | "
        f"TP={m_l.matriz.tp} TN={m_l.matriz.tn} FP={m_l.matriz.fp} FN={m_l.matriz.fn}"
    )

    print()
    print(
        f"Fuente correcta en top-5 ({fuente_todos[1]} casos con respuesta): "
        f"{fuente_todos[0]}/{fuente_todos[1]} ({fuente_todos[2]:.1f}%)"
    )

    print()
    print(f"=== POR CATEGORÍA SOBRE LOS {len(casos)} CASOS (aciertos/casos) ===")
    print("Categoría               | U 0.865 |  Laya")
    print("------------------------|---------|------")
    for fila in tabla_cat:
        u_txt = f"{fila.aciertos['umbral_0865']}/{fila.casos}"
        l_txt = f"{fila.aciertos['laya']}/{fila.casos}"
        print(f"{fila.categoria:<23} | {u_txt:>7} | {l_txt:>5}")

    print()
    print(f"Resultados guardados en: {args.salida_csv}")

    if args.salida_resumen_json is not None:
        fold_por_idx: dict[int, int] = {}
        for num_fold, idxs in enumerate(cv_laya.folds):
            for idx in idxs:
                fold_por_idx[idx] = num_fold

        detalle_casos = []
        for idx, caso in enumerate(casos):
            num_fold = fold_por_idx[idx]
            detalle_casos.append(
                {
                    "id": caso.id,
                    "pregunta": caso.pregunta,
                    "categoria": caso.categoria,
                    "espera_evidencia": caso.espera_evidencia,
                    "best_score": caso.best_score,
                    "fuente_en_topk": caso.fuente_en_topk,
                    "fold": num_fold,
                    "umbral_laya_fold": round(cv_laya.umbrales_por_fold[num_fold], 3),
                    "prob_ticket_laya": round(probs_laya[idx], 6),
                    "decisiones": {
                        m: evidencia_desde_nivel(predicciones[m][idx]) for m in METODOS
                    },
                }
            )
        resumen = {
            "semilla": args.semilla,
            "k_folds": args.folds,
            "total_casos": len(casos),
            "espera_evidencia": n_ev,
            "falta_evidencia": n_falta,
            "pares_ruido": pares_ruido,
            "fuente_en_topk": {
                "aciertos": fuente_todos[0],
                "total": fuente_todos[1],
                "porcentaje": round(fuente_todos[2], 2),
            },
            "metodos": {
                "umbral_0865": {
                    "umbral": args.umbral_fijo,
                    "metricas": _resumen_metricas_dict(res_umbral_fijo.metricas),
                },
                "laya": {
                    "umbrales_por_fold": [round(u, 3) for u in cv_laya.umbrales_por_fold],
                    "metricas": _resumen_metricas_dict(cv_laya.metricas_oof),
                },
            },
            "por_categoria": [
                {
                    "categoria": f.categoria,
                    "casos": f.casos,
                    "aciertos": dict(f.aciertos),
                    "porcentajes": {k: round(v, 2) for k, v in f.porcentajes.items()},
                }
                for f in tabla_cat
            ],
            "recursos": {
                "tiempo_carga_laya_s": round(load_s, 2),
                "tamano_modelo_mb": round(modelo_mb, 2),
                "ram_base_mb": round(rss_base, 1),
                "ram_carga_mb": round(rss_carga, 1),
                "ram_laya_mb": round(rss_laya, 1),
                "ram_extra_carga_mb": round(rss_carga - rss_base, 1),
                "ram_extra_laya_mb": round(rss_laya - rss_base, 1),
                "ram_pico_mb": round(pico_laya, 1),
                "ram_pico_extra_mb": round(pico_laya - rss_base, 1),
                "latencia_mediana_umbral_fijo_ms": round(lat_umbral_fijo_ms, 4),
                "latencia_mediana_laya_ms": round(lat_laya_med, 2),
                "truncados_laya": truncados_laya,
            },
            "detalle_casos": detalle_casos,
        }
        args.salida_resumen_json.parent.mkdir(parents=True, exist_ok=True)
        args.salida_resumen_json.write_text(
            json.dumps(resumen, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        print(f"Resumen JSON guardado en: {args.salida_resumen_json}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
