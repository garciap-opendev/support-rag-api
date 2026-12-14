"""Extracción de top-k fragmentos para la comparativa umbral vs. Laya (Paso 1).

Corre dentro del contenedor `api` contra la base PostgreSQL local:
    docker compose up -d db
    docker compose run --rm --no-deps `
      -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db `
      -v "C:\\Users\\poliszuk_f\\Desktop\\Manuales Omint:/manuales:ro" `
      api python -m eval.comparativa_fragmentos --manuales /manuales

Reutiliza de `eval/casos_oro.py` la carga de los 145 casos, el cliente temporal,
la ingesta de los manuales de Omint y `eval/repo_prueba/docs/`, `buscar_fragmentos_casos`
(`k=5`) y la limpieza total al finalizar.

Guarda `eval/resultados/fragmentos_casos.jsonl` (ignorado en `.gitignore` por contener
texto de los manuales del cliente).
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import sys
from typing import Any

from eval.casos_oro import (
    CARPETA_RESULTADOS,
    K_DEFECTO,
    CasoOro,
    fuente_en_topk,
    recuperar_fragmentos_con_ingesta_temporal,
)

ARCHIVO_SALIDA_FRAGMENTOS = CARPETA_RESULTADOS / "fragmentos_casos.jsonl"


def construir_registro_caso(
    caso: CasoOro,
    fragmentos: Sequence[Any],
    *,
    k: int = K_DEFECTO,
) -> dict[str, Any]:
    """Serializa un caso y sus top-k fragmentos para la comparativa offline."""
    top_k = list(fragmentos[:k])
    best_score = max((float(frag.score) for frag in top_k), default=None)
    en_topk = fuente_en_topk(top_k, caso.fuentes) if caso.espera_evidencia else None
    return {
        "id": caso.id,
        "pregunta": caso.pregunta,
        "categoria": caso.categoria,
        "espera_evidencia": caso.espera_evidencia,
        "best_score": best_score,
        "fuente_en_topk": en_topk,
        "fragmentos": [
            {
                "texto": frag.fragmento,
                "documento": frag.path or frag.filename,
                "pagina": frag.pagina,
                "score": float(frag.score),
            }
            for frag in top_k
        ],
    }


def guardar_fragmentos_casos(
    ruta: Path,
    casos: Sequence[CasoOro],
    fragmentos_por_caso: Mapping[str, Sequence[Any]],
    *,
    k: int = K_DEFECTO,
) -> list[dict[str, Any]]:
    """Escribe `fragmentos_casos.jsonl` (UTF-8 sin BOM, LF) y devuelve los registros."""
    registros = [
        construir_registro_caso(caso, fragmentos_por_caso.get(caso.id, ()), k=k)
        for caso in casos
    ]
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with ruta.open("w", encoding="utf-8", newline="\n") as fh:
        for reg in registros:
            fh.write(json.dumps(reg, ensure_ascii=False) + "\n")
    return registros


def ejecutar_extraccion(
    carpeta_manuales: Path,
    *,
    k: int = K_DEFECTO,
    ruta_salida: Path = ARCHIVO_SALIDA_FRAGMENTOS,
) -> list[dict[str, Any]]:
    """Ingesta en un cliente temporal, busca k fragmentos por caso, limpia y guarda JSONL."""
    casos, fragmentos_por_caso = recuperar_fragmentos_con_ingesta_temporal(
        carpeta_manuales, k=k
    )
    registros = guardar_fragmentos_casos(
        ruta_salida, casos, fragmentos_por_caso, k=k
    )

    con_evidencia = [r for r in registros if r["espera_evidencia"]]
    con_fuente = sum(1 for r in con_evidencia if r["fuente_en_topk"])
    pct_fuente = (con_fuente / len(con_evidencia) * 100.0) if con_evidencia else 0.0
    print(f"Casos procesados: {len(registros)} (k={k})")
    print(
        f"Fuente correcta en el top-{k}: {con_fuente}/{len(con_evidencia)} "
        f"({pct_fuente:.1f}% de los casos con respuesta)"
    )
    print(f"Salida guardada en {ruta_salida} ({ruta_salida.stat().st_size} B).")
    return registros


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.comparativa_fragmentos",
        description="Extrae top-k fragmentos de los 145 casos funcionales para la comparativa.",
    )
    parser.add_argument(
        "--manuales",
        type=Path,
        required=True,
        help="carpeta con Manual_OMINT_Auditor.pdf y Manual_OMINT_Supervisor.pdf",
    )
    parser.add_argument(
        "--salida",
        type=Path,
        default=ARCHIVO_SALIDA_FRAGMENTOS,
        help=f"ruta del JSONL de salida (por defecto: {ARCHIVO_SALIDA_FRAGMENTOS})",
    )
    parser.add_argument("--k", type=int, default=K_DEFECTO)
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        ejecutar_extraccion(args.manuales, k=args.k, ruta_salida=args.salida)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
