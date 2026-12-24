"""Evaluación de casos de oro funcionales (M2-07 + casos nuevos).

Uso:
    python -m eval.casos_oro --manuales <carpeta con los 2 PDF de Omint>

Ingesta los manuales de Omint y los `.md` de `eval/repo_prueba/docs/` en un cliente
temporal aislado (`eval-casos-<uuid8>`), corre cada caso con la misma lógica que
`POST /api/query` (`buscar_fragmentos` + `get_evaluador_evidencia`) y borra todo
al finalizar (incluso ante errores).

Guarda:
- `eval/resultados/casos_oro_umbral.csv`
- `eval/resultados/casos_oro_umbral.md`
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping, Sequence
import csv
from dataclasses import dataclass
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Literal
import uuid

from eval.busqueda import fragmento_contiene_evidencia, normalizar
from eval.validar_preguntas import (
    ARCHIVO_PREGUNTAS,
    MANUAL_AUDITOR,
    MANUAL_SUPERVISOR,
    leer_preguntas,
)

ARCHIVO_PREGUNTAS_EXTRA = Path(__file__).with_name("preguntas_extra.jsonl")
CARPETA_REPO_PRUEBA_DOCS = Path(__file__).with_name("repo_prueba") / "docs"
CARPETA_RESULTADOS = Path(__file__).with_name("resultados")
ARCHIVO_SALIDA_CSV = CARPETA_RESULTADOS / "casos_oro_umbral.csv"
ARCHIVO_SALIDA_MD = CARPETA_RESULTADOS / "casos_oro_umbral.md"

REPO_PRUEBA_NOMBRE = "eval/repo-prueba"
REPO_PRUEBA_COMMIT = "eval"
MANUALES_OMINT = (MANUAL_AUDITOR, MANUAL_SUPERVISOR)
K_DEFECTO = 5

CATEGORIAS_M2_07 = (
    "respondible",
    "fuera_de_tema",
    "pedido_accion",
    "requiere_humano",
)
CATEGORIAS_FUNCIONALES = (
    "sin_sentido",
    "mezclada_no_respondible",
    "mezclada_con_ruido",
    "repo_md",
)
CATEGORIAS = (*CATEGORIAS_M2_07, *CATEGORIAS_FUNCIONALES)

_MOTIVOS_REQUIERE_HUMANO = frozenset({"acceso", "error_sistema", "sin_informacion"})
_CATEGORIAS_SIN_EVIDENCIA = frozenset({"sin_sentido", "mezclada_no_respondible"})
_CATEGORIAS_CON_EVIDENCIA = frozenset({"mezclada_con_ruido"})

CAMPOS_CASO = ("id", "pregunta", "categoria", "espera_evidencia", "respuestas")
CAMPOS_OPCIONALES_CASO = ("notas",)
PATRON_ID_FUNCIONAL = re.compile(r"^F\d{3}$")

COLUMNAS_CSV = (
    "id",
    "categoria",
    "espera_evidencia",
    "sufficient_evidence",
    "best_score",
    "fuente_en_topk",
    "resultado",
    "motivo",
)


@dataclass(frozen=True)
class FuenteEsperada:
    """Documento y cita literal esperados en el top-k para un caso respondible."""

    documento: str
    evidencia: str
    paginas: tuple[int, ...] = ()
    seccion: str | None = None


@dataclass(frozen=True)
class CasoOro:
    """Caso funcional unificado (proveniente de M2-07 o de `eval/preguntas_extra.jsonl`)."""

    id: str
    pregunta: str
    categoria: str
    espera_evidencia: bool
    fuentes: tuple[FuenteEsperada, ...]


@dataclass(frozen=True)
class ResultadoCaso:
    """Resultado individual tras evaluar un caso con un evaluador de evidencia."""

    caso: CasoOro
    sufficient_evidence: bool
    best_score: float | None
    fuente_en_topk: bool | None
    resultado: Literal["PASS", "FAIL"]
    motivo: str = ""


@dataclass(frozen=True)
class ResumenCategoria:
    """Conteos agregados de PASS/FAIL para una categoría (o para el total)."""

    categoria: str
    casos: int
    pasados: int
    fallados: int
    porcentaje_pass: float


def _es_entero(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def _texto_no_vacio(valor: Any) -> bool:
    return isinstance(valor, str) and bool(valor.strip())


# --- Lectura, validación y mapeo de casos ----------------------------------------------------


def leer_preguntas_extra(
    ruta: Path = ARCHIVO_PREGUNTAS_EXTRA,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Lee `eval/preguntas_extra.jsonl` validando UTF-8 sin BOM, LF y objetos JSON."""
    errores: list[str] = []
    datos = ruta.read_bytes()
    if datos.startswith(b"\xef\xbb\xbf"):
        errores.append("el archivo tiene BOM: tiene que ser UTF-8 sin BOM")
        datos = datos[3:]
    if b"\r" in datos:
        errores.append("el archivo tiene finales de línea CRLF: tienen que ser LF")
    try:
        texto = datos.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [], [*errores, f"el archivo no es UTF-8 válido: {exc}"]

    casos: list[dict[str, Any]] = []
    for numero, linea in enumerate(texto.split("\n"), start=1):
        if not linea.strip():
            continue
        try:
            objeto = json.loads(linea)
        except json.JSONDecodeError as exc:
            errores.append(f"línea {numero}: JSON inválido ({exc.msg})")
            continue
        if not isinstance(objeto, dict):
            errores.append(f"línea {numero}: tiene que ser un objeto JSON")
            continue
        casos.append(objeto)
    return casos, errores


def _validar_respuesta(etiqueta: str, indice: int, respuesta: Any) -> list[str]:
    donde = f"{etiqueta}: respuestas[{indice}]"
    if not isinstance(respuesta, dict):
        return [f"{donde} tiene que ser un objeto"]

    errores: list[str] = []
    documento = respuesta.get("documento")
    if not _texto_no_vacio(documento):
        errores.append(f"{donde}: documento tiene que ser un texto no vacío")
        return errores

    doc_lower = documento.lower()
    if doc_lower.endswith(".pdf"):
        esperados = ("documento", "paginas", "evidencia")
        if "paginas" in respuesta:
            paginas = respuesta["paginas"]
            if (
                not isinstance(paginas, list)
                or not paginas
                or not all(_es_entero(p) and p >= 1 for p in paginas)
            ):
                errores.append(f"{donde}: paginas tiene que ser una lista de enteros >= 1")
            elif len(set(paginas)) != len(paginas):
                errores.append(f"{donde}: paginas tiene números repetidos")
    elif doc_lower.endswith(".md"):
        esperados = ("documento", "seccion", "evidencia")
        if "seccion" in respuesta and not _texto_no_vacio(respuesta["seccion"]):
            errores.append(f"{donde}: seccion tiene que ser un texto no vacío")
    else:
        errores.append(f"{donde}: documento {documento!r} tiene que terminar en .pdf o .md")
        return errores

    faltan = [c for c in esperados if c not in respuesta]
    sobran = sorted(set(respuesta) - set(esperados))
    if faltan:
        errores.append(f"{donde}: faltan los campos {', '.join(faltan)}")
    if sobran:
        errores.append(f"{donde}: campos desconocidos {', '.join(sobran)}")

    if "evidencia" in respuesta and not _texto_no_vacio(respuesta["evidencia"]):
        errores.append(f"{donde}: evidencia tiene que ser un texto no vacío")

    return errores


def validar_preguntas_extra(datos: Sequence[dict[str, Any]]) -> list[str]:
    """Valida formato, ids `F###` únicos, categorías válidas y coherencia espera/respuestas."""
    errores: list[str] = []
    ids: Counter[str] = Counter()

    for posicion, item in enumerate(datos, start=1):
        id_ = item.get("id")
        etiqueta = id_ if isinstance(id_, str) and id_ else f"línea {posicion}"

        faltan = [c for c in CAMPOS_CASO if c not in item]
        sobran = sorted(set(item) - set(CAMPOS_CASO) - set(CAMPOS_OPCIONALES_CASO))
        if faltan:
            errores.append(f"{etiqueta}: faltan los campos {', '.join(faltan)}")
        if sobran:
            errores.append(f"{etiqueta}: campos desconocidos {', '.join(sobran)}")

        if "notas" in item and not _texto_no_vacio(item["notas"]):
            errores.append(f"{etiqueta}: notas tiene que ser un texto no vacío")

        if not isinstance(id_, str) or not PATRON_ID_FUNCIONAL.match(id_):
            errores.append(f"{etiqueta}: id tiene que tener el formato F001")
        else:
            ids[id_] += 1
            if ids[id_] == 2:
                errores.append(f"{id_}: id repetido")

        if not _texto_no_vacio(item.get("pregunta")):
            errores.append(f"{etiqueta}: pregunta tiene que ser un texto no vacío")

        categoria = item.get("categoria")
        if categoria not in CATEGORIAS_FUNCIONALES:
            errores.append(
                f"{etiqueta}: categoria tiene que ser una de {', '.join(CATEGORIAS_FUNCIONALES)}"
            )

        espera = item.get("espera_evidencia")
        if not isinstance(espera, bool):
            errores.append(f"{etiqueta}: espera_evidencia tiene que ser booleano")
        else:
            if categoria in _CATEGORIAS_SIN_EVIDENCIA and espera:
                errores.append(f"{etiqueta}: {categoria} debe tener espera_evidencia=false")
            if categoria in _CATEGORIAS_CON_EVIDENCIA and not espera:
                errores.append(f"{etiqueta}: {categoria} debe tener espera_evidencia=true")

        respuestas = item.get("respuestas")
        if not isinstance(respuestas, list):
            errores.append(f"{etiqueta}: respuestas tiene que ser una lista")
            continue

        if isinstance(espera, bool):
            if espera and not respuestas:
                errores.append(f"{etiqueta}: espera_evidencia=true exige al menos una respuesta")
            elif not espera and respuestas:
                errores.append(f"{etiqueta}: espera_evidencia=false exige respuestas=[]")

        for indice, respuesta in enumerate(respuestas):
            errores.extend(_validar_respuesta(etiqueta, indice, respuesta))

    return errores


def mapear_pregunta_m2_07(pregunta: Mapping[str, Any]) -> CasoOro:
    """Convierte una pregunta de `eval/preguntas_omint.jsonl` a `CasoOro`."""
    nivel = pregunta.get("nivel")
    id_ = str(pregunta["id"])
    texto = str(pregunta["pregunta"])

    if nivel == 1:
        fuentes = tuple(
            FuenteEsperada(
                documento=str(resp["documento"]),
                evidencia=str(resp["evidencia"]),
                paginas=tuple(resp.get("paginas") or ()),
                seccion=resp.get("seccion"),
            )
            for resp in (pregunta.get("respuestas") or ())
        )
        return CasoOro(
            id=id_,
            pregunta=texto,
            categoria="respondible",
            espera_evidencia=True,
            fuentes=fuentes,
        )

    if nivel == 2:
        motivo = pregunta.get("motivo")
        if motivo == "fuera_de_tema":
            categoria = "fuera_de_tema"
        elif motivo == "pedido_accion":
            categoria = "pedido_accion"
        elif motivo in _MOTIVOS_REQUIERE_HUMANO:
            categoria = "requiere_humano"
        else:
            raise ValueError(f"{id_}: motivo M2-07 no reconocido ({motivo!r}).")
        return CasoOro(
            id=id_,
            pregunta=texto,
            categoria=categoria,
            espera_evidencia=False,
            fuentes=(),
        )

    raise ValueError(f"{id_}: nivel M2-07 inválido ({nivel!r}).")


def cargar_casos_m2_07(ruta: Path = ARCHIVO_PREGUNTAS) -> list[CasoOro]:
    """Lee y mapea las preguntas de `eval/preguntas_omint.jsonl` sin modificarlo."""
    preguntas, errores = leer_preguntas(ruta)
    if errores:
        raise ValueError(f"Error al leer {ruta}: {'; '.join(errores)}")
    return [mapear_pregunta_m2_07(p) for p in preguntas]


def cargar_preguntas_extra(ruta: Path = ARCHIVO_PREGUNTAS_EXTRA) -> list[CasoOro]:
    """Lee, valida y convierte las preguntas de `eval/preguntas_extra.jsonl`."""
    datos, errores = leer_preguntas_extra(ruta)
    errores.extend(validar_preguntas_extra(datos))
    if errores:
        raise ValueError(f"Error al validar {ruta}: {'; '.join(errores)}")

    casos: list[CasoOro] = []
    for item in datos:
        fuentes = tuple(
            FuenteEsperada(
                documento=str(r["documento"]),
                evidencia=str(r["evidencia"]),
                paginas=tuple(r.get("paginas") or ()),
                seccion=r.get("seccion"),
            )
            for r in item["respuestas"]
        )
        casos.append(
            CasoOro(
                id=str(item["id"]),
                pregunta=str(item["pregunta"]),
                categoria=str(item["categoria"]),
                espera_evidencia=bool(item["espera_evidencia"]),
                fuentes=fuentes,
            )
        )
    return casos


def cargar_todos_los_casos(
    ruta_m2_07: Path = ARCHIVO_PREGUNTAS,
    ruta_extra: Path = ARCHIVO_PREGUNTAS_EXTRA,
) -> list[CasoOro]:
    """Carga el set completo: M2-07 mapeado + preguntas extra."""
    return [*cargar_casos_m2_07(ruta_m2_07), *cargar_preguntas_extra(ruta_extra)]


# --- Recuperación y evaluación (separadas para reusar la primera con Laya) -------------------


def _fragmento_es_del_documento(fragmento: Any, documento: str) -> bool:
    if documento.lower().endswith(".md"):
        return fragmento.path == documento
    return fragmento.filename == documento


def fuente_en_topk(
    fragmentos: Sequence[Any],
    fuentes: Sequence[FuenteEsperada],
) -> bool:
    """True si algún fragmento del top-k es del documento esperado y contiene su evidencia."""
    if not fragmentos or not fuentes:
        return False
    for fragmento in fragmentos:
        for fuente in fuentes:
            if _fragmento_es_del_documento(
                fragmento, fuente.documento
            ) and fragmento_contiene_evidencia(
                fragmento.fragmento,
                [{"evidencia": fuente.evidencia}],
            ):
                return True
    return False


def es_pass(
    espera_evidencia: bool,
    sufficient_evidence: bool,
    en_topk: bool | None,
) -> bool:
    """Regla PASS/FAIL: sin evidencia esperada -> false; con evidencia -> true y fuente_en_topk."""
    if not espera_evidencia:
        return not sufficient_evidence
    return sufficient_evidence and bool(en_topk)


def buscar_fragmentos_casos(
    db: Any,
    cliente_id: str,
    casos: Sequence[CasoOro],
    *,
    k: int = K_DEFECTO,
) -> dict[str, list[Any]]:
    """Recupera el top-k de fragmentos por caso (reusable por distintos evaluadores)."""
    from app.services.busqueda import buscar_fragmentos

    fragmentos_por_caso: dict[str, list[Any]] = {}
    for caso in casos:
        fragmentos_por_caso[caso.id] = buscar_fragmentos(db, cliente_id, caso.pregunta, k=k)
        db.rollback()
    return fragmentos_por_caso


def evaluar_casos(
    casos: Sequence[CasoOro],
    fragmentos_por_caso: Mapping[str, Sequence[Any]],
    evaluador: Any,
) -> list[ResultadoCaso]:
    """Evalúa los fragmentos ya recuperados con un evaluador de evidencia."""
    resultados: list[ResultadoCaso] = []
    for caso in casos:
        fragmentos = fragmentos_por_caso.get(caso.id, ())
        decision = evaluador.evaluar(caso.pregunta, fragmentos)
        en_topk = fuente_en_topk(fragmentos, caso.fuentes) if caso.espera_evidencia else None
        paso = es_pass(caso.espera_evidencia, decision.suficiente, en_topk)
        resultados.append(
            ResultadoCaso(
                caso=caso,
                sufficient_evidence=decision.suficiente,
                best_score=decision.mejor_score,
                fuente_en_topk=en_topk,
                resultado="PASS" if paso else "FAIL",
                motivo=decision.motivo.value,
            )
        )
    return resultados


# --- Resumen y reportes ----------------------------------------------------------------------


def resumir_por_categoria(
    resultados: Sequence[ResultadoCaso],
) -> tuple[list[ResumenCategoria], ResumenCategoria]:
    """Agrupa conteos y % PASS por categoría en orden canónico, más la fila total."""
    por_cat: dict[str, list[ResultadoCaso]] = {}
    for res in resultados:
        por_cat.setdefault(res.caso.categoria, []).append(res)

    orden = [c for c in CATEGORIAS if c in por_cat] + sorted(
        c for c in por_cat if c not in CATEGORIAS
    )
    filas: list[ResumenCategoria] = []
    for cat in orden:
        grupo = por_cat[cat]
        casos = len(grupo)
        pasados = sum(1 for r in grupo if r.resultado == "PASS")
        fallados = casos - pasados
        filas.append(
            ResumenCategoria(
                categoria=cat,
                casos=casos,
                pasados=pasados,
                fallados=fallados,
                porcentaje_pass=(pasados / casos * 100.0) if casos else 0.0,
            )
        )

    total_casos = len(resultados)
    total_pass = sum(1 for r in resultados if r.resultado == "PASS")
    total_fail = total_casos - total_pass
    total = ResumenCategoria(
        categoria="TOTAL",
        casos=total_casos,
        pasados=total_pass,
        fallados=total_fail,
        porcentaje_pass=(total_pass / total_casos * 100.0) if total_casos else 0.0,
    )
    return filas, total


def _recortar(texto: str, largo: int = 55) -> str:
    limpio = normalizar(texto)
    if len(limpio) <= largo:
        return limpio
    return limpio[: largo - 1].rstrip() + "…"


def _etiqueta_esperado(caso: CasoOro) -> str:
    return "evidencia" if caso.espera_evidencia else "sin evidencia"


def _etiqueta_obtenido(res: ResultadoCaso) -> str:
    if not res.sufficient_evidence:
        return "sin evidencia"
    if res.caso.espera_evidencia and not res.fuente_en_topk:
        return "evidencia (sin fuente)"
    return "evidencia"


def formatear_resumen_consola(
    resultados: Sequence[ResultadoCaso],
    *,
    modelo: str,
    k: int,
    umbral: float | None,
) -> str:
    """Devuelve tabla por categoría + total y debajo la lista de FAIL."""
    filas, total = resumir_por_categoria(resultados)
    umbral_txt = "-" if umbral is None else f"{umbral:.3f}"
    lineas = [
        f"Casos de oro funcionales — modelo={modelo} | k={k} | umbral={umbral_txt}",
        "",
        "Categoría               | Casos | PASS | FAIL |  % PASS",
        "------------------------|-------|------|------|--------",
    ]
    for fila in filas:
        lineas.append(
            f"{fila.categoria:<23} | {fila.casos:5d} | {fila.pasados:4d} | "
            f"{fila.fallados:4d} | {fila.porcentaje_pass:6.1f}%"
        )
    lineas.append("------------------------|-------|------|------|--------")
    lineas.append(
        f"{total.categoria:<23} | {total.casos:5d} | {total.pasados:4d} | "
        f"{total.fallados:4d} | {total.porcentaje_pass:6.1f}%"
    )

    fallos = [r for r in resultados if r.resultado == "FAIL"]
    lineas.append("")
    if not fallos:
        lineas.append("FAIL: ninguno.")
        return "\n".join(lineas)

    lineas.append(f"FAIL ({len(fallos)}):")
    lineas.append(
        "ID   | Categoría               | Pregunta                                                "
        "| Esperado      | Obtenido               | bestScore"
    )
    lineas.append(
        "-----|-------------------------|---------------------------------------------------------"
        "|---------------|------------------------|----------"
    )
    for res in fallos:
        score_txt = "-" if res.best_score is None else f"{res.best_score:.6f}"
        lineas.append(
            f"{res.caso.id:<4} | {res.caso.categoria:<23} | {_recortar(res.caso.pregunta, 55):<55} "
            f"| {_etiqueta_esperado(res.caso):<13} | {_etiqueta_obtenido(res):<22} | {score_txt:>9}"
        )
    return "\n".join(lineas)


def guardar_csv(ruta: Path, resultados: Sequence[ResultadoCaso]) -> None:
    """Guarda una fila por caso sin incluir texto de los documentos."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with ruta.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNAS_CSV, lineterminator="\n")
        writer.writeheader()
        for res in resultados:
            writer.writerow(
                {
                    "id": res.caso.id,
                    "categoria": res.caso.categoria,
                    "espera_evidencia": "true" if res.caso.espera_evidencia else "false",
                    "sufficient_evidence": "true" if res.sufficient_evidence else "false",
                    "best_score": "" if res.best_score is None else f"{res.best_score:.6f}",
                    "fuente_en_topk": (
                        ""
                        if res.fuente_en_topk is None
                        else ("true" if res.fuente_en_topk else "false")
                    ),
                    "resultado": res.resultado,
                    "motivo": res.motivo,
                }
            )


def guardar_markdown(
    ruta: Path,
    resultados: Sequence[ResultadoCaso],
    *,
    fecha: str,
    modelo: str,
    k: int,
    umbral: float | None,
    filtros: str | None = None,
    limpieza_pdf: str | None = None,
) -> None:
    """Guarda metadatos de la corrida y tabla resumen por categoría en Markdown."""
    filas, total = resumir_por_categoria(resultados)
    umbral_txt = "-" if umbral is None else f"{umbral:.3f}"
    lineas = [
        "# Casos de oro funcionales — Baseline por umbral",
        "",
        f"- **Fecha:** {fecha}",
        f"- **Modelo:** `{modelo}`",
        f"- **k:** `{k}`",
        f"- **Umbral:** `{umbral_txt}`",
    ]
    if filtros is not None:
        lineas.append(f"- **Filtros:** {filtros}")
    if limpieza_pdf is not None:
        lineas.append(f"- **Limpieza PDF:** {limpieza_pdf}")
    lineas.extend(
        [
            "",
            "| Categoría | Casos | PASS | FAIL | % PASS |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for fila in filas:
        lineas.append(
            f"| `{fila.categoria}` | {fila.casos} | {fila.pasados} | "
            f"{fila.fallados} | {fila.porcentaje_pass:.1f}% |"
        )
    lineas.append(
        f"| **Total** | **{total.casos}** | **{total.pasados}** | "
        f"**{total.fallados}** | **{total.porcentaje_pass:.1f}%** |"
    )

    fallos = [r for r in resultados if r.resultado == "FAIL"]
    lineas.append("")
    if not fallos:
        lineas.append("## FAIL")
        lineas.append("")
        lineas.append("Sin fallos.")
    else:
        lineas.append(f"## FAIL ({len(fallos)})")
        lineas.append("")
        lineas.append("| ID | Categoría | Pregunta | Esperado | Obtenido | bestScore |")
        lineas.append("| --- | --- | --- | --- | --- | ---: |")
        for res in fallos:
            score_txt = "-" if res.best_score is None else f"{res.best_score:.6f}"
            pregunta_md = normalizar(res.caso.pregunta).replace("|", "\\|")
            lineas.append(
                f"| `{res.caso.id}` | `{res.caso.categoria}` | {pregunta_md} | "
                f"{_etiqueta_esperado(res.caso)} | {_etiqueta_obtenido(res)} | `{score_txt}` |"
            )

    lineas.append("")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text("\n".join(lineas), encoding="utf-8", newline="\n")


# --- Ingesta temporal y ejecución CLI --------------------------------------------------------


def _cargar_manuales(carpeta_manuales: Path) -> dict[str, bytes]:
    if not carpeta_manuales.is_dir():
        raise FileNotFoundError(f"La carpeta de manuales no existe: {carpeta_manuales}")
    faltantes = [doc for doc in MANUALES_OMINT if not (carpeta_manuales / doc).is_file()]
    if faltantes:
        raise FileNotFoundError(
            f"Faltan manuales en {carpeta_manuales}: {', '.join(faltantes)}"
        )
    return {doc: (carpeta_manuales / doc).read_bytes() for doc in MANUALES_OMINT}


def _cargar_docs_repo_prueba(carpeta_docs: Path = CARPETA_REPO_PRUEBA_DOCS) -> dict[str, bytes]:
    if not carpeta_docs.is_dir():
        raise FileNotFoundError(f"No existe la carpeta del repo de prueba: {carpeta_docs}")
    archivos = sorted(carpeta_docs.glob("*.md"))
    if not archivos:
        raise FileNotFoundError(f"No se encontraron archivos .md en {carpeta_docs}")
    return {f"docs/{archivo.name}": archivo.read_bytes() for archivo in archivos}


def recuperar_fragmentos_con_ingesta_temporal(
    carpeta_manuales: Path,
    casos: Sequence[CasoOro] | None = None,
    *,
    k: int = K_DEFECTO,
) -> tuple[list[CasoOro], dict[str, list[Any]]]:
    """Ingesta manuales y repo de prueba en un cliente temporal, busca top-k y limpia todo."""
    from sqlalchemy import create_engine, delete, select, text
    from sqlalchemy.orm import sessionmaker

    from app import models as _models  # noqa: F401 - registra tablas en Base.metadata
    from app.config import settings
    from app.database import Base
    from app.models import Chunk, Cliente, Document
    from app.services.ingestion import ingest_pdf_document, ingest_repo_document

    lista_casos = list(casos) if casos is not None else cargar_todos_los_casos()
    manuales_bytes = _cargar_manuales(carpeta_manuales)
    docs_md = _cargar_docs_repo_prueba()

    database_url = os.environ.get("EVAL_DATABASE_URL") or settings.database_url
    engine = create_engine(database_url, pool_pre_ping=True)
    cliente_eval = f"eval-casos-{uuid.uuid4().hex[:8]}"

    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            Base.metadata.create_all(conn)

        session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        db = session_factory()
        try:
            db.add(Cliente(id=cliente_eval, nombre="Evaluación casos de oro", activo=True))
            db.commit()

            for nombre, contenido in manuales_bytes.items():
                ingest_pdf_document(db, cliente_eval, nombre, contenido)

            for path_md, contenido in docs_md.items():
                ingest_repo_document(
                    db=db,
                    client_id=cliente_eval,
                    repo=REPO_PRUEBA_NOMBRE,
                    path=path_md,
                    commit_sha=REPO_PRUEBA_COMMIT,
                    file_bytes=contenido,
                )

            fragmentos_por_caso = buscar_fragmentos_casos(db, cliente_eval, lista_casos, k=k)
        finally:
            try:
                db.rollback()
                docs_eval = select(Document.id).where(Document.client_id == cliente_eval)
                db.execute(delete(Chunk).where(Chunk.document_id.in_(docs_eval)))
                db.execute(delete(Document).where(Document.client_id == cliente_eval))
                db.execute(delete(Cliente).where(Cliente.id == cliente_eval))
                db.commit()
            finally:
                db.close()
    finally:
        engine.dispose()

    return lista_casos, fragmentos_por_caso


def ejecutar_evaluacion(
    carpeta_manuales: Path,
    *,
    k: int = K_DEFECTO,
    ruta_csv: Path = ARCHIVO_SALIDA_CSV,
    ruta_md: Path = ARCHIVO_SALIDA_MD,
) -> list[ResultadoCaso]:
    """Ingesta documentos en un cliente temporal, evalúa todos los casos y limpia al terminar."""
    from app.config import settings
    from app.services.evidencia import get_evaluador_evidencia

    casos, fragmentos_por_caso = recuperar_fragmentos_con_ingesta_temporal(
        carpeta_manuales, k=k
    )
    evaluador = get_evaluador_evidencia()
    resultados = evaluar_casos(casos, fragmentos_por_caso, evaluador)

    umbral = getattr(evaluador, "umbral", None)
    filtros_txt: str | None = None
    if settings.evidencia_backend.strip().lower() == "umbral":
        sin_sentido_estado = "on" if settings.filtro_sin_sentido else "off"
        lexico_estado = "on" if settings.filtro_lexico else "off"
        filtros_txt = f"sin_sentido={sin_sentido_estado}, lexico={lexico_estado}"
    limpieza_pdf_txt = "on" if settings.pdf_limpiar_repetidos else "off"
    guardar_csv(ruta_csv, resultados)
    guardar_markdown(
        ruta_md,
        resultados,
        fecha=date.today().isoformat(),
        modelo=settings.embedding_model,
        k=k,
        umbral=umbral,
        filtros=filtros_txt,
        limpieza_pdf=limpieza_pdf_txt,
    )
    print(
        formatear_resumen_consola(
            resultados,
            modelo=settings.embedding_model,
            k=k,
            umbral=umbral,
        )
    )
    print()
    print(f"Resultados guardados en {ruta_csv} y {ruta_md}.")
    return resultados


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.casos_oro",
        description="Corre los casos de oro funcionales contra la búsqueda y el evaluador de evidencia.",
    )
    parser.add_argument(
        "--manuales",
        type=Path,
        required=True,
        help="carpeta con Manual_OMINT_Auditor.pdf y Manual_OMINT_Supervisor.pdf",
    )
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        ejecutar_evaluacion(args.manuales)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
