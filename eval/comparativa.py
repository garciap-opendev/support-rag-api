"""Comparativa umbral vectorial (0.865) vs. Laya sin entrenar sobre los 145 casos funcionales (Paso 2).

Corre en CPU usando el entorno aislado de Laya (`C:\\dev\\venv-laya`), sin base de datos
ni búsquedas nuevas (lee `eval/resultados/fragmentos_casos.jsonl`):
    $env:USE_TF="0"; $env:HF_HUB_DISABLE_XET="1"; $env:HF_HUB_OFFLINE="1"
    C:\\dev\\venv-laya\\Scripts\\python -m eval.comparativa

Las funciones puras (carga de fragmentos, detección de pares F015–F020, split
estratificado 60/40, ajuste de umbral en train, métricas en test, validación
cruzada 5-fold y tabla por categoría) no importan `laya` y se prueban en
`tests/test_comparativa.py`.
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
from typing import Any, Literal

from eval.casos_oro import CARPETA_RESULTADOS, CATEGORIAS, CasoOro, cargar_todos_los_casos
from eval.metricas import (
    MetricasClasificacion,
    ModoUmbral,
    ResultadoValidacionCruzada,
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
ARCHIVO_SPLIT_CSV = CARPETA_RESULTADOS / "comparativa_split.csv"
ARCHIVO_COMPARATIVA_CSV = CARPETA_RESULTADOS / "comparativa.csv"

UMBRAL_FIJO = 0.865
SEMILLA_DEFECTO = 42
PROPORCION_TRAIN_DEFECTO = 0.6
FOLDS_CV_DEFECTO = 5

METODOS = (
    "umbral_0865",
    "laya",
)

COLUMNAS_SPLIT_CSV = ("id", "conjunto")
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
    """Evaluación de un método sobre test (con umbral ajustado solo en train si aplica)."""

    codigo: str
    umbral: float
    predichos_test: tuple[int, ...]
    metricas_test: MetricasClasificacion


@dataclass(frozen=True)
class FilaCategoria:
    """Aciertos y porcentaje de acierto en test de cada método para una categoría."""

    categoria: str
    casos_test: int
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


# --- Split estratificado 60/40 con pares agrupados -------------------------------------------


def _redondeo_mitad_arriba(valor: float) -> int:
    return int(valor + 0.5)


def generar_split_estratificado(
    casos: Sequence[CasoFragmentos | CasoOro],
    pares_ruido: Mapping[str, str],
    *,
    proporcion_train: float = PROPORCION_TRAIN_DEFECTO,
    semilla: int = SEMILLA_DEFECTO,
) -> dict[str, Literal["train", "test"]]:
    """Genera un split train/test estratificado por categoría manteniendo juntos los pares ruido/origen."""
    if not (0.0 < proporcion_train < 1.0):
        raise ValueError("proporcion_train debe estar entre 0 y 1.")

    por_id = {c.id: c for c in casos}
    if len(por_id) != len(casos):
        raise ValueError("Hay ids repetidos en la lista de casos.")

    for id_ruido, id_origen in pares_ruido.items():
        if id_ruido not in por_id or id_origen not in por_id:
            raise ValueError(
                f"El par ({id_ruido!r}, {id_origen!r}) refiere a un id inexistente en los casos."
            )

    rng = random.Random(semilla)
    split: dict[str, Literal["train", "test"]] = {}

    # 1. Asignar los pares (mezclada_con_ruido, pregunta origen de M2-07) juntos.
    pares_ordenados = sorted(pares_ruido.items())
    if pares_ordenados:
        rng.shuffle(pares_ordenados)
        n_pares_train = _redondeo_mitad_arriba(len(pares_ordenados) * proporcion_train)
        if len(pares_ordenados) >= 2:
            n_pares_train = max(1, min(len(pares_ordenados) - 1, n_pares_train))
        for idx, (id_ruido, id_origen) in enumerate(pares_ordenados):
            conjunto: Literal["train", "test"] = "train" if idx < n_pares_train else "test"
            split[id_ruido] = conjunto
            split[id_origen] = conjunto

    # 2. Completar cada categoría en orden canónico respetando la proporción 60/40.
    categorias_presentes = {c.categoria for c in casos}
    orden_categorias = [c for c in CATEGORIAS if c in categorias_presentes] + sorted(
        categorias_presentes - set(CATEGORIAS)
    )

    for cat in orden_categorias:
        todos_cat = [c for c in casos if c.categoria == cat]
        restantes = [c for c in todos_cat if c.id not in split]
        if not restantes:
            continue

        ya_train = sum(1 for c in todos_cat if split.get(c.id) == "train")
        objetivo_train = _redondeo_mitad_arriba(len(todos_cat) * proporcion_train)
        if len(todos_cat) >= 2:
            objetivo_train = max(1, min(len(todos_cat) - 1, objetivo_train))
        faltan_train = max(0, min(len(restantes), objetivo_train - ya_train))

        con_ev = [c for c in restantes if c.espera_evidencia]
        sin_ev = [c for c in restantes if not c.espera_evidencia]

        if con_ev and sin_ev:
            # Categoría mixta (como `repo_md`): conserva ambas clases en train y test.
            rng.shuffle(con_ev)
            rng.shuffle(sin_ev)
            n_sin_train = _redondeo_mitad_arriba(len(sin_ev) * proporcion_train)
            if len(sin_ev) >= 2:
                n_sin_train = max(1, min(len(sin_ev) - 1, n_sin_train))
            min_sin = max(0, faltan_train - len(con_ev))
            max_sin = min(len(sin_ev), faltan_train)
            n_sin_train = max(min_sin, min(max_sin, n_sin_train))
            n_con_train = faltan_train - n_sin_train

            for idx, caso in enumerate(con_ev):
                split[caso.id] = "train" if idx < n_con_train else "test"
            for idx, caso in enumerate(sin_ev):
                split[caso.id] = "train" if idx < n_sin_train else "test"
        else:
            rng.shuffle(restantes)
            for idx, caso in enumerate(restantes):
                split[caso.id] = "train" if idx < faltan_train else "test"

    return split


# --- Ajuste de umbral solo en train, evaluación en test y CV 5-fold agrupada -----------------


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
    reales_test: Sequence[int],
    valores_test: Sequence[float],
    umbral: float,
    *,
    modo: ModoUmbral,
) -> ResultadoMetodo:
    """Evalúa un umbral fijo directamente sobre test (sin ajuste)."""
    pred_test = _clasificar_por_modo(valores_test, umbral, modo)
    metricas = calcular_metricas(reales_test, pred_test)
    return ResultadoMetodo(
        codigo=codigo,
        umbral=umbral,
        predichos_test=tuple(pred_test),
        metricas_test=metricas,
    )


def ajustar_y_evaluar_metodo(
    codigo: str,
    reales_train: Sequence[int],
    valores_train: Sequence[float],
    reales_test: Sequence[int],
    valores_test: Sequence[float],
    umbrales: Sequence[float],
    *,
    modo: ModoUmbral,
) -> ResultadoMetodo:
    """Ajusta el umbral únicamente sobre train (maximizando exactitud balanceada) y evalúa en test."""
    barrido_train = barrer_umbrales(reales_train, valores_train, umbrales, modo=modo)
    umbral_elegido = barrido_train.mejor.umbral
    pred_test = _clasificar_por_modo(valores_test, umbral_elegido, modo)
    metricas_test = calcular_metricas(reales_test, pred_test)
    return ResultadoMetodo(
        codigo=codigo,
        umbral=umbral_elegido,
        predichos_test=tuple(pred_test),
        metricas_test=metricas_test,
    )


def validacion_cruzada_agrupada(
    casos: Sequence[CasoFragmentos | CasoOro],
    valores: Sequence[float],
    umbrales: Sequence[float],
    *,
    modo: ModoUmbral,
    pares_ruido: Mapping[str, str],
    k_folds: int = FOLDS_CV_DEFECTO,
    semilla: int = SEMILLA_DEFECTO,
) -> ResultadoValidacionCruzada:
    """CV k-fold estratificada por categoría/clase manteniendo juntos los pares ruido/origen."""
    if isinstance(k_folds, bool) or not isinstance(k_folds, int) or k_folds < 2:
        raise ValueError("k_folds debe ser un entero >= 2.")
    if len(casos) != len(valores):
        raise ValueError(
            f"casos ({len(casos)}) y valores ({len(valores)}) deben tener el mismo largo."
        )
    if not umbrales:
        raise ValueError("La lista de umbrales no puede estar vacía.")

    indice_por_id = {c.id: idx for idx, c in enumerate(casos)}
    reales = [nivel_desde_evidencia(c.espera_evidencia) for c in casos]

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

    predichos_oof = [0] * len(casos)
    umbrales_fold: list[float] = []

    for fold_val in range(k_folds):
        val_set = set(folds[fold_val])
        train_idx = [i for i in range(len(casos)) if i not in val_set]
        val_idx = sorted(val_set)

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
    return ResultadoValidacionCruzada(
        k_folds=k_folds,
        semilla=semilla,
        umbrales_por_fold=tuple(umbrales_fold),
        metricas_oof=metricas_oof,
    )


# --- Tabla por categoría y guardado de CSVs --------------------------------------------------


def calcular_tabla_por_categoria(
    casos_test: Sequence[CasoFragmentos | CasoOro],
    predicciones_por_metodo: Mapping[str, Sequence[int]],
) -> list[FilaCategoria]:
    """Calcula aciertos y % de acierto en test por categoría para cada método."""
    for metodo, preds in predicciones_por_metodo.items():
        if len(preds) != len(casos_test):
            raise ValueError(
                f"El método {metodo!r} tiene {len(preds)} predicciones para {len(casos_test)} casos."
            )

    reales = [nivel_desde_evidencia(c.espera_evidencia) for c in casos_test]
    categorias_presentes = {c.categoria for c in casos_test}
    orden = [c for c in CATEGORIAS if c in categorias_presentes] + sorted(
        categorias_presentes - set(CATEGORIAS)
    )

    filas: list[FilaCategoria] = []
    for cat in orden:
        idxs = [i for i, c in enumerate(casos_test) if c.categoria == cat]
        aciertos: dict[str, int] = {}
        porcentajes: dict[str, float] = {}
        for metodo, preds in predicciones_por_metodo.items():
            ok = sum(1 for i in idxs if preds[i] == reales[i])
            aciertos[metodo] = ok
            porcentajes[metodo] = (ok / len(idxs) * 100.0) if idxs else 0.0
        filas.append(
            FilaCategoria(
                categoria=cat,
                casos_test=len(idxs),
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


def guardar_split_csv(
    ruta: Path,
    casos: Sequence[CasoFragmentos | CasoOro],
    split: Mapping[str, str],
) -> None:
    """Guarda `eval/resultados/comparativa_split.csv` con columnas `id,conjunto`."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with ruta.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNAS_SPLIT_CSV, lineterminator="\n")
        writer.writeheader()
        for caso in casos:
            writer.writerow({"id": caso.id, "conjunto": split[caso.id]})


def guardar_comparativa_csv(
    ruta: Path,
    casos_test: Sequence[CasoFragmentos | CasoOro],
    predicciones_por_metodo: Mapping[str, Sequence[int]],
) -> None:
    """Guarda una fila por caso de test sin texto de los manuales (`true`=evidencia, `false`=falta)."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with ruta.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNAS_COMPARATIVA_CSV, lineterminator="\n")
        writer.writeheader()
        for idx, caso in enumerate(casos_test):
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
    parser.add_argument("--salida-split", type=Path, default=ARCHIVO_SPLIT_CSV)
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
    print(f"Casos cargados: {len(casos)} | Pares ruido->M2-07 verificados: {pares_ruido}")

    split = generar_split_estratificado(
        casos,
        pares_ruido,
        proporcion_train=PROPORCION_TRAIN_DEFECTO,
        semilla=args.semilla,
    )
    guardar_split_csv(args.salida_split, casos, split)

    idx_train = [i for i, c in enumerate(casos) if split[c.id] == "train"]
    idx_test = [i for i, c in enumerate(casos) if split[c.id] == "test"]
    casos_test = [casos[i] for i in idx_test]

    reales_todos = [nivel_desde_evidencia(c.espera_evidencia) for c in casos]
    reales_train = [reales_todos[i] for i in idx_train]
    reales_test = [reales_todos[i] for i in idx_test]

    scores_todos = [score_seguro(c.best_score) for c in casos]
    scores_test = [scores_todos[i] for i in idx_test]

    print(
        f"Split (semilla={args.semilla}): train={len(idx_train)} "
        f"(evidencia={sum(1 for r in reales_train if r == 1)}, falta={sum(1 for r in reales_train if r == 2)}) | "
        f"test={len(idx_test)} "
        f"(evidencia={sum(1 for r in reales_test if r == 1)}, falta={sum(1 for r in reales_test if r == 2)})"
    )

    # Método por umbral fijo (antes de cargar Laya para aislar RAM base).
    res_umbral_fijo = evaluar_umbral_fijo(
        "umbral_0865", reales_test, scores_test, args.umbral_fijo, modo="score"
    )
    lat_umbral_fijo_ms = _medir_latencia_umbral_ms(scores_test, args.umbral_fijo)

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
    probs_laya_todos, lats_laya_todos, truncados_laya = _inferir_laya(agent, casos)
    rss_laya, pico_laya = memoria_proceso_mb()
    print(
        f"Laya listo: mediana={statistics.median(lats_laya_todos):.1f} ms | "
        f"truncados={truncados_laya}/{len(casos)} | "
        f"RAM={rss_laya:.1f} MB (delta={rss_laya - rss_base:+.1f} MB, pico={pico_laya:.1f} MB)"
    )

    umbrales_prob = generar_umbrales(
        args.umbral_prob_inicio, args.umbral_prob_fin, args.umbral_prob_paso
    )
    res_laya = ajustar_y_evaluar_metodo(
        "laya",
        reales_train,
        [probs_laya_todos[i] for i in idx_train],
        reales_test,
        [probs_laya_todos[i] for i in idx_test],
        umbrales_prob,
        modo="probabilidad",
    )

    # Validación cruzada 5-fold (referencia sobre los 145 casos, respetando pares).
    cv_umbral_fijo_metricas = calcular_metricas(
        reales_todos, clasificar_por_score(scores_todos, args.umbral_fijo)
    )
    cv_laya = validacion_cruzada_agrupada(
        casos,
        probs_laya_todos,
        umbrales_prob,
        modo="probabilidad",
        pares_ruido=pares_ruido,
        k_folds=args.folds,
        semilla=args.semilla,
    )

    resultados_metodos = {
        "umbral_0865": res_umbral_fijo,
        "laya": res_laya,
    }
    predicciones_test = {k: v.predichos_test for k, v in resultados_metodos.items()}
    guardar_comparativa_csv(args.salida_csv, casos_test, predicciones_test)

    tabla_cat = calcular_tabla_por_categoria(casos_test, predicciones_test)
    fuente_todos = calcular_tasa_fuente_topk(casos)
    fuente_test = calcular_tasa_fuente_topk(casos_test)
    lat_laya_test_med = statistics.median([lats_laya_todos[i] for i in idx_test])

    print()
    print("=== RESULTADOS EN TEST ===")
    for codigo, res in resultados_metodos.items():
        m = res.metricas_test
        print(
            f"  {codigo:<14} (u={res.umbral:.3f}) | ExBal={_formato_pct(m.exactitud_balanceada):>6} | "
            f"RecFalta={_formato_pct(m.recall_n2):>6} | PrecFalta={_formato_pct(m.precision_n2):>6} | "
            f"Exac={_formato_pct(m.exactitud):>6} | "
            f"TP={m.matriz.tp} TN={m.matriz.tn} FP={m.matriz.fp} FN={m.matriz.fn}"
        )

    print()
    print(
        f"Fuente correcta en top-5 (145 casos): {fuente_todos[0]}/{fuente_todos[1]} ({fuente_todos[2]:.1f}%)"
    )
    print(
        f"Fuente correcta en top-5 (test):      {fuente_test[0]}/{fuente_test[1]} ({fuente_test[2]:.1f}%)"
    )

    print()
    print("=== POR CATEGORÍA EN TEST (aciertos/casos) ===")
    print("Categoría               | U 0.865 |  Laya")
    print("------------------------|---------|------")
    for fila in tabla_cat:
        u_txt = f"{fila.aciertos['umbral_0865']}/{fila.casos_test}"
        l_txt = f"{fila.aciertos['laya']}/{fila.casos_test}"
        print(f"{fila.categoria:<23} | {u_txt:>7} | {l_txt:>5}")

    print()
    print(f"=== REFERENCIA: CV {args.folds}-FOLD OOF SOBRE LOS {len(casos)} CASOS (semilla={args.semilla}) ===")
    print(
        f"  umbral_0865 fijo    | ExBal={_formato_pct(cv_umbral_fijo_metricas.exactitud_balanceada)} | "
        f"RecFalta={_formato_pct(cv_umbral_fijo_metricas.recall_n2)} | "
        f"PrecFalta={_formato_pct(cv_umbral_fijo_metricas.precision_n2)}"
    )
    mc = cv_laya.metricas_oof
    print(
        f"  laya                | ExBal={_formato_pct(mc.exactitud_balanceada)} | "
        f"RecFalta={_formato_pct(mc.recall_n2)} | PrecFalta={_formato_pct(mc.precision_n2)} | "
        f"umbrales={[round(u, 3) for u in cv_laya.umbrales_por_fold]}"
    )

    print()
    print(f"Split guardado en: {args.salida_split}")
    print(f"Resultados test guardados en: {args.salida_csv}")

    if args.salida_resumen_json is not None:
        detalle_test = []
        for pos, idx in enumerate(idx_test):
            caso = casos[idx]
            detalle_test.append(
                {
                    "id": caso.id,
                    "pregunta": caso.pregunta,
                    "categoria": caso.categoria,
                    "espera_evidencia": caso.espera_evidencia,
                    "best_score": caso.best_score,
                    "fuente_en_topk": caso.fuente_en_topk,
                    "prob_ticket_laya": round(probs_laya_todos[idx], 6),
                    "decisiones": {
                        m: evidencia_desde_nivel(predicciones_test[m][pos]) for m in METODOS
                    },
                }
            )
        resumen = {
            "semilla": args.semilla,
            "total_casos": len(casos),
            "train": {
                "total": len(idx_train),
                "espera_evidencia": sum(1 for r in reales_train if r == 1),
                "falta_evidencia": sum(1 for r in reales_train if r == 2),
            },
            "test": {
                "total": len(idx_test),
                "espera_evidencia": sum(1 for r in reales_test if r == 1),
                "falta_evidencia": sum(1 for r in reales_test if r == 2),
            },
            "pares_ruido": pares_ruido,
            "fuente_en_topk_todos": {
                "aciertos": fuente_todos[0],
                "total": fuente_todos[1],
                "porcentaje": round(fuente_todos[2], 2),
            },
            "fuente_en_topk_test": {
                "aciertos": fuente_test[0],
                "total": fuente_test[1],
                "porcentaje": round(fuente_test[2], 2),
            },
            "metodos_test": {
                codigo: {
                    "umbral": res.umbral,
                    "metricas": _resumen_metricas_dict(res.metricas_test),
                }
                for codigo, res in resultados_metodos.items()
            },
            "por_categoria_test": [
                {
                    "categoria": f.categoria,
                    "casos_test": f.casos_test,
                    "aciertos": dict(f.aciertos),
                    "porcentajes": {k: round(v, 2) for k, v in f.porcentajes.items()},
                }
                for f in tabla_cat
            ],
            "cv_5fold_todos": {
                "umbral_0865": {
                    "umbral": args.umbral_fijo,
                    "metricas": _resumen_metricas_dict(cv_umbral_fijo_metricas),
                },
                "laya": {
                    "umbrales_por_fold": [round(u, 3) for u in cv_laya.umbrales_por_fold],
                    "metricas": _resumen_metricas_dict(cv_laya.metricas_oof),
                },
            },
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
                "latencia_mediana_laya_todos_ms": round(statistics.median(lats_laya_todos), 2),
                "latencia_mediana_laya_test_ms": round(lat_laya_test_med, 2),
                "truncados_laya": truncados_laya,
            },
            "detalle_test": detalle_test,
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
