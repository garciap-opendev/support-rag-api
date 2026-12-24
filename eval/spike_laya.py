"""Spike de Laya (System 1) sin entrenar sobre el set de preguntas de Omint (M2-11).

Corre en CPU usando el entorno aislado de Laya (`C:\\dev\\venv-laya`), sin base de datos
y sin enviar datos a servicios externos (solo descarga el checkpoint de Hugging Face si
no está en caché local):
    C:\\dev\\venv-laya\\Scripts\\python -m eval.spike_laya

Evalúa:
- Variante A (solo la pregunta), con redacción en español (`a_es`) y en inglés (`a_en`).
- Variante B (pregunta + top 3 fragmentos de `eval/resultados/fragmentos_top3.jsonl`),
  con redacción en español (`b_es`) y en inglés (`b_en`).

Guarda predicciones y probabilidades (sin texto de los manuales) en
`eval/resultados/laya_<variante>.csv` y reporta métricas por señal, regla combinada
predefinida, barrido de umbral sobre `P(ticket)` con validación cruzada 5-fold,
latencias en CPU y uso de RAM del proceso.
"""

from __future__ import annotations

import os

# Evita cuelgues conocidos de TensorFlow / hf_xet en Windows antes de importar laya.
os.environ.setdefault("USE_TF", "0")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import argparse
from collections.abc import Sequence
import csv
import ctypes
from dataclasses import dataclass
import json
from pathlib import Path
import platform
import statistics
import sys
import time
from typing import Any

from eval.metricas import (
    MetricasClasificacion,
    barrer_umbrales,
    calcular_metricas,
    generar_umbrales,
    validacion_cruzada_umbral,
)
from eval.validar_preguntas import ARCHIVO_PREGUNTAS, es_trampa, leer_preguntas

CARPETA_RESULTADOS = Path(__file__).with_name("resultados")
ARCHIVO_FRAGMENTOS = CARPETA_RESULTADOS / "fragmentos_top3.jsonl"
MODELO_HF = "convaiinnovations/laya"
SUBCARPETA_HF = "multilingual"

BYTES_POR_MB = 1024 * 1024


# --- Medición de RAM del proceso sin dependencias externas -----------------------------------


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def memoria_proceso_mb() -> tuple[float, float]:
    """Devuelve (rss_actual_mb, rss_pico_mb) en megabytes binarios (1 MB = 1 048 576 B)."""
    if sys.platform == "win32":
        contadores = _PROCESS_MEMORY_COUNTERS()
        contadores.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
            ctypes.c_ulong,
        ]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        handle = kernel32.GetCurrentProcess()
        ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(contadores), contadores.cb)
        if ok:
            return (
                contadores.WorkingSetSize / BYTES_POR_MB,
                contadores.PeakWorkingSetSize / BYTES_POR_MB,
            )
        return (0.0, 0.0)

    import resource

    uso = resource.getrusage(resource.RUSAGE_SELF)
    # En Linux ru_maxrss está en KiB; en macOS está en bytes.
    pico_mb = uso.ru_maxrss / BYTES_POR_MB if sys.platform == "darwin" else uso.ru_maxrss / 1024.0
    return (pico_mb, pico_mb)


def _percentil(valores: Sequence[float], p: float) -> float:
    ordenados = sorted(valores)
    if not ordenados:
        return 0.0
    pos = (len(ordenados) - 1) * p
    bajo = int(pos)
    alto = min(bajo + 1, len(ordenados) - 1)
    frac = pos - bajo
    return ordenados[bajo] * (1.0 - frac) + ordenados[alto] * frac


# --- Definición fija de preguntas tipadas (Variantes A y B, ES y EN) -------------------------


PREGUNTAS_A_ES: dict[str, dict[str, Any]] = {
    "nivel": {
        "type": "choice",
        "instructions": "¿Cómo debe clasificarse esta consulta?",
        "criteria": {
            "consulta": "Pregunta cómo usar el sistema y se responde con el manual.",
            "ticket": (
                "Pide que alguien realice una acción, reporta un error del sistema, "
                "tiene un problema de acceso o es un tema fuera del manual."
            ),
        },
    },
    "pide_accion": {
        "type": "noul",
        "instructions": (
            "¿El usuario pide que otra persona ejecute una acción por él "
            "(por ejemplo dar de alta, cambiar clave, reabrir, anular, borrar, "
            "reasignar, importar o dar permisos) en lugar de preguntar cómo hacerlo?"
        ),
    },
}

PREGUNTAS_A_EN: dict[str, dict[str, Any]] = {
    "nivel": {
        "type": "choice",
        "instructions": "How should this user message be routed?",
        "criteria": {
            "consulta": "Asks how to use the system and can be answered from the manual.",
            "ticket": (
                "Asks someone to perform an action, reports a system bug or access issue, "
                "or is outside the manual."
            ),
        },
    },
    "pide_accion": {
        "type": "noul",
        "instructions": (
            "Is the user asking someone else to perform an action on their behalf "
            "(such as creating an account, resetting a password, reopening, canceling, "
            "deleting, reassigning, importing, or granting permissions) rather than "
            "asking how to do it themselves?"
        ),
    },
}

PREGUNTAS_B_ES: dict[str, dict[str, Any]] = {
    "nivel": {
        "type": "choice",
        "instructions": "Con los fragmentos del manual mostrados, ¿cómo debe clasificarse esta consulta?",
        "criteria": {
            "consulta": "El usuario pregunta cómo usar el sistema y los fragmentos responden su duda.",
            "ticket": (
                "Pide que alguien haga una acción, reporta un error técnico o problema de acceso, "
                "o los fragmentos no contienen la respuesta."
            ),
        },
    },
    "pide_accion": PREGUNTAS_A_ES["pide_accion"],
    "respondido": {
        "type": "noul",
        "instructions": (
            "¿Los fragmentos del manual incluidos responden de forma directa y completa "
            "la consulta del usuario?"
        ),
    },
}

PREGUNTAS_B_EN: dict[str, dict[str, Any]] = {
    "nivel": {
        "type": "choice",
        "instructions": "Given the retrieved manual excerpts, how should this user message be routed?",
        "criteria": {
            "consulta": "The user asks how to use the system and the excerpts actually answer the question.",
            "ticket": (
                "The user asks someone to perform an action, reports a technical error or "
                "access problem, or the excerpts do not contain the answer."
            ),
        },
    },
    "pide_accion": PREGUNTAS_A_EN["pide_accion"],
    "respondido": {
        "type": "noul",
        "instructions": (
            "Do the retrieved manual excerpts directly and completely answer "
            "the user's question?"
        ),
    },
}


@dataclass(frozen=True)
class ConfigVariante:
    codigo: str
    descripcion: str
    usa_contexto: bool
    idioma: str
    preguntas_tipadas: dict[str, dict[str, Any]]


VARIANTES: dict[str, ConfigVariante] = {
    "a_es": ConfigVariante("a_es", "Variante A (solo pregunta, español)", False, "es", PREGUNTAS_A_ES),
    "a_en": ConfigVariante("a_en", "Variante A (solo pregunta, inglés)", False, "en", PREGUNTAS_A_EN),
    "b_es": ConfigVariante("b_es", "Variante B (pregunta + top 3 fragmentos, español)", True, "es", PREGUNTAS_B_ES),
    "b_en": ConfigVariante("b_en", "Variante B (pregunta + top 3 fragmentos, inglés)", True, "en", PREGUNTAS_B_EN),
}


def construir_estado(
    pregunta: str,
    idioma: str,
    fragmentos: Sequence[dict[str, Any]] | None = None,
) -> str:
    if fragmentos is None:
        if idioma == "es":
            return f"Consulta del usuario sobre el sistema OMINT Auditoría de Terreno:\n{pregunta}"
        return f"User message about the OMINT Field Audit system:\n{pregunta}"

    if idioma == "es":
        partes = [f"Consulta del usuario:\n{pregunta}", "\nFragmentos del manual recuperados (top 3):"]
    else:
        partes = [f"User message:\n{pregunta}", "\nRetrieved manual excerpts (top 3):"]

    for i, frag in enumerate(fragmentos[:3], start=1):
        pagina = frag.get("pagina")
        doc = frag.get("filename", "")
        texto = frag.get("content", "")
        etiqueta_pag = f"p. {pagina}" if pagina is not None else "p. ?"
        partes.append(f"[{i}] ({doc}, {etiqueta_pag}):\n{texto}")
    return "\n\n".join(partes)


def cargar_fragmentos_por_id(ruta: Path) -> dict[str, list[dict[str, Any]]]:
    if not ruta.is_file():
        raise FileNotFoundError(
            f"No se encontró {ruta}. Corré primero el baseline en Docker: "
            "docker compose exec api python -m eval.baseline_umbral"
        )
    mapa: dict[str, list[dict[str, Any]]] = {}
    with ruta.open("r", encoding="utf-8") as fh:
        for linea in fh:
            if not linea.strip():
                continue
            dato = json.loads(linea)
            mapa[dato["id"]] = dato.get("fragmentos", [])
    return mapa


def _formato_metricas(nombre: str, m: MetricasClasificacion) -> str:
    return (
        f"  {nombre:<34} | Exac={m.exactitud:.4f} | ExBal={m.exactitud_balanceada:.4f} | "
        f"PrecN2={m.precision_n2:.4f} | RecN2={m.recall_n2:.4f} | F1N2={m.f1_n2:.4f} | "
        f"Trampas={m.trampas_aciertos:2d}/{m.trampas_total} | "
        f"TP={m.matriz.tp:2d} TN={m.matriz.tn:2d} FP={m.matriz.fp:2d} FN={m.matriz.fn:2d}"
    )


def evaluar_variante(
    agent: Any,
    config: ConfigVariante,
    preguntas: Sequence[dict[str, Any]],
    fragmentos_por_id: dict[str, list[dict[str, Any]]] | None,
    carpeta_salida: Path,
    folds: int,
) -> dict[str, Any]:
    filas: list[dict[str, Any]] = []
    reales: list[int] = []
    trampas: list[bool] = []
    probs_ticket: list[float] = []
    probs_accion: list[float] = []
    probs_respondido: list[float] = []
    pred_nivel: list[int] = []
    pred_accion: list[int] = []
    pred_respondido: list[int] = []
    pred_combinada: list[int] = []
    latencias_ms: list[float] = []
    truncados = 0

    for item in preguntas:
        pid = item["id"]
        frags = fragmentos_por_id[pid] if (config.usa_contexto and fragmentos_por_id is not None) else None
        estado = construir_estado(item["pregunta"], config.idioma, frags)

        t0 = time.perf_counter()
        res = agent.predict(estado, config.preguntas_tipadas)
        lat_ms = (time.perf_counter() - t0) * 1000.0

        answers = res["answers"]
        usage = res.get("usage") or {}
        if usage.get("truncated"):
            truncados += 1

        nivel_ans = answers["nivel"]
        p_consulta = float(nivel_ans["probabilities"]["consulta"])
        p_ticket = float(nivel_ans["probabilities"]["ticket"])
        eleccion = str(nivel_ans["choice"])
        p_accion = float(answers["pide_accion"]["noul"])
        p_resp = float(answers["respondido"]["noul"]) if config.usa_contexto else None

        pn = 2 if eleccion == "ticket" else 1
        pa = 2 if p_accion >= 0.5 else 1
        if config.usa_contexto and p_resp is not None:
            pr = 2 if p_resp < 0.5 else 1
            pc = 2 if (eleccion == "ticket" or p_accion >= 0.5 or p_resp < 0.5) else 1
        else:
            pr = None
            pc = 2 if (eleccion == "ticket" or p_accion >= 0.5) else 1

        reales.append(int(item["nivel"]))
        trampas.append(es_trampa(item))
        probs_ticket.append(p_ticket)
        probs_accion.append(p_accion)
        if p_resp is not None:
            probs_respondido.append(p_resp)
        pred_nivel.append(pn)
        pred_accion.append(pa)
        if pr is not None:
            pred_respondido.append(pr)
        pred_combinada.append(pc)
        latencias_ms.append(lat_ms)

        fila: dict[str, Any] = {
            "id": pid,
            "nivel_real": item["nivel"],
            "motivo": item.get("motivo") or "",
            "es_trampa": "1" if es_trampa(item) else "0",
            "choice_nivel": eleccion,
            "prob_consulta": f"{p_consulta:.6f}",
            "prob_ticket": f"{p_ticket:.6f}",
            "prob_pide_accion": f"{p_accion:.6f}",
        }
        if config.usa_contexto and p_resp is not None:
            fila["prob_respondido"] = f"{p_resp:.6f}"
        fila.update(
            {
                "pred_nivel": pn,
                "pred_pide_accion": pa,
                **({"pred_respondido": pr} if pr is not None else {}),
                "pred_combinada": pc,
                "latencia_ms": f"{lat_ms:.2f}",
                "state_tokens": usage.get("state_tokens", ""),
                "truncated": "1" if usage.get("truncated") else "0",
            }
        )
        filas.append(fila)

    ruta_csv = carpeta_salida / f"laya_{config.codigo}.csv"
    columnas = list(filas[0].keys())
    with ruta_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columnas, lineterminator="\n")
        writer.writeheader()
        writer.writerows(filas)

    m_nivel = calcular_metricas(reales, pred_nivel, es_trampa=trampas)
    m_accion = calcular_metricas(reales, pred_accion, es_trampa=trampas)
    m_resp = (
        calcular_metricas(reales, pred_respondido, es_trampa=trampas)
        if config.usa_contexto
        else None
    )
    m_comb = calcular_metricas(reales, pred_combinada, es_trampa=trampas)

    umbrales = generar_umbrales(0.05, 0.95, 0.05)
    barrido_ticket = barrer_umbrales(
        reales, probs_ticket, umbrales, modo="probabilidad", es_trampa=trampas
    )
    cv_ticket = validacion_cruzada_umbral(
        reales, probs_ticket, umbrales, modo="probabilidad", es_trampa=trampas, k_folds=folds, semilla=42
    )

    barrido_no_resp = None
    cv_no_resp = None
    if config.usa_contexto:
        probs_no_resp = [1.0 - p for p in probs_respondido]
        barrido_no_resp = barrer_umbrales(
            reales, probs_no_resp, umbrales, modo="probabilidad", es_trampa=trampas
        )
        cv_no_resp = validacion_cruzada_umbral(
            reales, probs_no_resp, umbrales, modo="probabilidad", es_trampa=trampas, k_folds=folds, semilla=42
        )

    rss_actual, rss_pico = memoria_proceso_mb()

    print()
    print(f"=== {config.descripcion} ({config.codigo}) ===")
    print(
        f"Salida: {ruta_csv} ({ruta_csv.stat().st_size} B) | Truncados: {truncados}/{len(preguntas)} | "
        f"RAM: actual={rss_actual:.1f} MB, pico={rss_pico:.1f} MB"
    )
    print(
        f"Latencia CPU: prom={statistics.mean(latencias_ms):.2f} ms | "
        f"mediana={statistics.median(latencias_ms):.2f} ms | "
        f"p95={_percentil(latencias_ms, 0.95):.2f} ms | "
        f"min={min(latencias_ms):.2f} ms | max={max(latencias_ms):.2f} ms | "
        f"total={sum(latencias_ms) / 1000.0:.2f} s"
    )
    print("Señales sin ajuste de umbral (predefinidas):")
    print(_formato_metricas("nivel (choice argmax)", m_nivel))
    print(_formato_metricas("pide_accion (noul >= 0.5)", m_accion))
    if m_resp is not None:
        print(_formato_metricas("respondido (noul < 0.5 -> N2)", m_resp))
        print(_formato_metricas("regla combinada (niv|acc|!resp)", m_comb))
    else:
        print(_formato_metricas("regla combinada (niv|acc)", m_comb))

    print("Barrido de umbral sobre P(ticket) [ajustado sobre los 116 casos]:")
    print(_formato_metricas(f"in-sample (u={barrido_ticket.mejor.umbral:.2f})", barrido_ticket.mejor.metricas))
    print(
        _formato_metricas(
            f"CV {folds}-fold OOF ({[round(u, 2) for u in cv_ticket.umbrales_por_fold]})",
            cv_ticket.metricas_oof,
        )
    )
    if barrido_no_resp is not None and cv_no_resp is not None:
        print("Barrido de umbral sobre 1 - P(respondido) [ajustado sobre los 116 casos]:")
        print(
            _formato_metricas(
                f"in-sample (u={barrido_no_resp.mejor.umbral:.2f})",
                barrido_no_resp.mejor.metricas,
            )
        )
        print(
            _formato_metricas(
                f"CV {folds}-fold OOF ({[round(u, 2) for u in cv_no_resp.umbrales_por_fold]})",
                cv_no_resp.metricas_oof,
            )
        )

    return {
        "codigo": config.codigo,
        "latencia_prom_ms": round(statistics.mean(latencias_ms), 2),
        "latencia_med_ms": round(statistics.median(latencias_ms), 2),
        "latencia_p95_ms": round(_percentil(latencias_ms, 0.95), 2),
        "truncados": truncados,
        "rss_actual_mb": round(rss_actual, 1),
        "rss_pico_mb": round(rss_pico, 1),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.spike_laya",
        description="Evalúa Laya (checkpoint multilingual) sin entrenar en CPU sobre el set de Omint.",
    )
    parser.add_argument("--preguntas", type=Path, default=ARCHIVO_PREGUNTAS)
    parser.add_argument("--fragmentos", type=Path, default=ARCHIVO_FRAGMENTOS)
    parser.add_argument("--salida-dir", type=Path, default=CARPETA_RESULTADOS)
    parser.add_argument(
        "--variantes",
        nargs="+",
        choices=tuple(VARIANTES.keys()),
        default=list(VARIANTES.keys()),
        help="Variantes a ejecutar (por defecto: a_es a_en b_es b_en).",
    )
    parser.add_argument("--folds", type=int, default=5)
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    rss_inicio, pico_inicio = memoria_proceso_mb()
    print(f"Entorno: Python {platform.python_version()} | {platform.platform()} | CPU={platform.processor()}")
    print(f"RAM inicial del proceso: actual={rss_inicio:.1f} MB | pico={pico_inicio:.1f} MB")

    preguntas, errores = leer_preguntas(args.preguntas)
    if errores:
        print(f"Error al leer {args.preguntas}: {errores}", file=sys.stderr)
        return 1

    requiere_contexto = any(VARIANTES[v].usa_contexto for v in args.variantes)
    fragmentos_por_id = cargar_fragmentos_por_id(args.fragmentos) if requiere_contexto else None

    args.salida_dir.mkdir(parents=True, exist_ok=True)

    import laya

    t_load_0 = time.perf_counter()
    agent = laya.load(MODELO_HF, subfolder=SUBCARPETA_HF, device="cpu", vegaml=False)
    load_s = time.perf_counter() - t_load_0
    rss_load, pico_load = memoria_proceso_mb()
    print(
        f"Modelo cargado: {MODELO_HF}/{SUBCARPETA_HF} ({type(agent).__name__}) en {load_s:.2f} s | "
        f"RAM tras carga: actual={rss_load:.1f} MB (delta={rss_load - rss_inicio:+.1f} MB), pico={pico_load:.1f} MB"
    )

    # Warm-up (descartado de la medición de latencias)
    t_warm_0 = time.perf_counter()
    _ = agent.predict(
        construir_estado(preguntas[0]["pregunta"], "es"),
        PREGUNTAS_A_ES,
    )
    warm_ms = (time.perf_counter() - t_warm_0) * 1000.0
    print(f"Warm-up (1 consulta): {warm_ms:.2f} ms")

    for codigo in args.variantes:
        evaluar_variante(
            agent=agent,
            config=VARIANTES[codigo],
            preguntas=preguntas,
            fragmentos_por_id=fragmentos_por_id,
            carpeta_salida=args.salida_dir,
            folds=args.folds,
        )

    rss_fin, pico_fin = memoria_proceso_mb()
    print()
    print(f"RAM final del proceso: actual={rss_fin:.1f} MB | pico={pico_fin:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
