"""Valida el set de preguntas de Omint (`eval/preguntas_omint.jsonl`).

Uso:
    python -m eval.validar_preguntas
    python -m eval.validar_preguntas --manuales C:\\dev\\manuales-omint
    python -m eval.validar_preguntas --muestra 20 --semilla 7

- Sin opciones valida el formato de cada línea y muestra un resumen.
- Con `--manuales` además abre cada PDF con la misma extracción que la ingesta
  (`extract_text_from_pdf`) y verifica que cada `evidencia` esté en alguna de sus páginas.
- Con `--muestra N` imprime una tabla Markdown con N preguntas al azar para revisar.

Sale con código 1 si encuentra errores. No usa la base ni la API.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Sequence
import json
from pathlib import Path
import random
import re
import sys
from typing import Any

ARCHIVO_PREGUNTAS = Path(__file__).with_name("preguntas_omint.jsonl")

MANUAL_AUDITOR = "Manual_OMINT_Auditor.pdf"
MANUAL_SUPERVISOR = "Manual_OMINT_Supervisor.pdf"

# Capítulos tal como figuran en el índice de cada manual (versión 3.0, 17/11/2026).
SECCIONES: dict[str, tuple[str, ...]] = {
    MANUAL_AUDITOR: (
        "Introducción a OMINT",
        "Ingreso y salida",
        "Instituciones",
        "Auditorías: encontrar un caso",
        "Información de la auditoría",
        "Comentarios",
        "Archivos adjuntos",
        "Mensajes de la auditoría",
        "Alertas: registrar débitos",
        "Alertas: materiales y situaciones especiales",
        "Dictamen y cierre",
        "Antecedentes del paciente",
        "Anexo · Catálogos de débitos y alertas",
    ),
    MANUAL_SUPERVISOR: (
        "Introducción a OMINT",
        "Ingreso y salida",
        "Tablero",
        "Importar: preparar el censo",
        "Importar: validar y confirmar",
        "Asignaciones y reasignaciones",
        "Auditorías: consulta y filtros",
        "Información y asistencia OMINT",
        "Comentarios",
        "Alertas: registrar débitos",
        "Alertas: materiales y situaciones especiales",
        "Adjuntos",
        "Historial, dictamen y cierre",
        "Anular y reabrir",
        "Mensajes operativos",
        "Reportes",
        "Exportar una auditoría",
        "Notificaciones",
        "Anexo · Catálogos de débitos y alertas",
        "Anexo · Plantilla del censo: campos principales",
        "Anexo · Plantilla del censo: preparación y fechas",
        "Anexo · Columnas de los reportes",
    ),
}

NIVELES = (1, 2)
ROLES = ("auditor", "supervisor", "ambos")
MOTIVOS = ("pedido_accion", "acceso", "error_sistema", "sin_informacion", "fuera_de_tema")

CAMPOS_OBLIGATORIOS = ("id", "pregunta", "nivel", "rol", "categoria", "respuestas", "motivo")
CAMPOS_OPCIONALES = ("notas",)
CAMPOS_RESPUESTA = ("documento", "paginas", "seccion", "evidencia")

MIN_PALABRAS_EVIDENCIA = 8
MAX_PALABRAS_EVIDENCIA = 25

# Los casos trampa se marcan con `notas` que empieza con este prefijo.
PREFIJO_TRAMPA = "Trampa:"

PATRON_ID = re.compile(r"^P\d{3}$")

Pregunta = dict[str, Any]
Extractor = Callable[[bytes], Sequence[Any]]


def normalizar(texto: str) -> str:
    """Colapsa los espacios (como hace la extracción de PDF de la ingesta)."""
    return " ".join(texto.split())


def clave_pregunta(texto: str) -> str:
    """Texto para detectar preguntas repetidas: minúsculas y espacios normalizados."""
    return normalizar(texto).lower()


def es_trampa(pregunta: Pregunta) -> bool:
    notas = pregunta.get("notas")
    return isinstance(notas, str) and notas.startswith(PREFIJO_TRAMPA)


def leer_preguntas(ruta: Path = ARCHIVO_PREGUNTAS) -> tuple[list[Pregunta], list[str]]:
    """Lee el JSONL. Devuelve las preguntas y los errores de archivo (BOM, CRLF, JSON)."""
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

    preguntas: list[Pregunta] = []
    for numero, linea in enumerate(texto.split("\n"), start=1):
        if not linea.strip():
            continue
        try:
            dato = json.loads(linea)
        except json.JSONDecodeError as exc:
            errores.append(f"línea {numero}: JSON inválido ({exc.msg})")
            continue
        if not isinstance(dato, dict):
            errores.append(f"línea {numero}: tiene que ser un objeto JSON")
            continue
        preguntas.append(dato)
    return preguntas, errores


def _es_entero(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def _texto_no_vacio(valor: Any) -> bool:
    return isinstance(valor, str) and bool(valor.strip())


def _validar_respuesta(etiqueta: str, indice: int, respuesta: Any) -> list[str]:
    donde = f"{etiqueta}: respuestas[{indice}]"
    if not isinstance(respuesta, dict):
        return [f"{donde} tiene que ser un objeto"]

    errores: list[str] = []
    faltan = [c for c in CAMPOS_RESPUESTA if c not in respuesta]
    sobran = sorted(set(respuesta) - set(CAMPOS_RESPUESTA))
    if faltan:
        errores.append(f"{donde}: faltan los campos {', '.join(faltan)}")
    if sobran:
        errores.append(f"{donde}: campos desconocidos {', '.join(sobran)}")

    documento = respuesta.get("documento")
    if "documento" in respuesta and documento not in SECCIONES:
        errores.append(
            f"{donde}: documento {documento!r} no es uno de {', '.join(SECCIONES)}"
        )

    paginas = respuesta.get("paginas")
    if "paginas" in respuesta:
        if (
            not isinstance(paginas, list)
            or not paginas
            or not all(_es_entero(p) and p >= 1 for p in paginas)
        ):
            errores.append(f"{donde}: paginas tiene que ser una lista de enteros >= 1")
        elif len(set(paginas)) != len(paginas):
            errores.append(f"{donde}: paginas tiene números repetidos")

    seccion = respuesta.get("seccion")
    if "seccion" in respuesta and documento in SECCIONES:
        if seccion not in SECCIONES[documento]:
            errores.append(f"{donde}: seccion {seccion!r} no está en el índice de {documento}")

    evidencia = respuesta.get("evidencia")
    if "evidencia" in respuesta:
        if not _texto_no_vacio(evidencia):
            errores.append(f"{donde}: evidencia tiene que ser un texto no vacío")
        else:
            palabras = len(evidencia.split())
            if not MIN_PALABRAS_EVIDENCIA <= palabras <= MAX_PALABRAS_EVIDENCIA:
                errores.append(
                    f"{donde}: evidencia tiene {palabras} palabras "
                    f"(tiene que tener entre {MIN_PALABRAS_EVIDENCIA} y {MAX_PALABRAS_EVIDENCIA})"
                )
    return errores


def _validar_pregunta(posicion: int, pregunta: Pregunta) -> list[str]:
    etiqueta = pregunta.get("id") if isinstance(pregunta.get("id"), str) else f"línea {posicion}"
    errores: list[str] = []

    faltan = [c for c in CAMPOS_OBLIGATORIOS if c not in pregunta]
    sobran = sorted(set(pregunta) - set(CAMPOS_OBLIGATORIOS) - set(CAMPOS_OPCIONALES))
    if faltan:
        errores.append(f"{etiqueta}: faltan los campos {', '.join(faltan)}")
    if sobran:
        errores.append(f"{etiqueta}: campos desconocidos {', '.join(sobran)}")

    id_ = pregunta.get("id")
    esperado = f"P{posicion:03d}"
    if not isinstance(id_, str) or not PATRON_ID.match(id_):
        errores.append(f"{etiqueta}: id tiene que tener el formato P001")
    elif id_ != esperado:
        errores.append(f"{etiqueta}: id no es correlativo (se esperaba {esperado})")

    if not _texto_no_vacio(pregunta.get("pregunta")):
        errores.append(f"{etiqueta}: pregunta tiene que ser un texto no vacío")
    if not _texto_no_vacio(pregunta.get("categoria")):
        errores.append(f"{etiqueta}: categoria tiene que ser un texto no vacío")
    if pregunta.get("rol") not in ROLES:
        errores.append(f"{etiqueta}: rol tiene que ser uno de {', '.join(ROLES)}")
    if "notas" in pregunta and not (
        pregunta["notas"] is None or _texto_no_vacio(pregunta["notas"])
    ):
        errores.append(f"{etiqueta}: notas tiene que ser un texto no vacío o null")

    nivel = pregunta.get("nivel")
    respuestas = pregunta.get("respuestas")
    motivo = pregunta.get("motivo")
    if not _es_entero(nivel) or nivel not in NIVELES:
        errores.append(f"{etiqueta}: nivel tiene que ser 1 o 2")
    if not isinstance(respuestas, list):
        errores.append(f"{etiqueta}: respuestas tiene que ser una lista")
        respuestas = []

    if nivel == 1:
        if not respuestas:
            errores.append(f"{etiqueta}: una pregunta Nivel 1 necesita al menos una respuesta")
        if motivo is not None:
            errores.append(f"{etiqueta}: una pregunta Nivel 1 tiene motivo null")
    elif nivel == 2:
        if respuestas:
            errores.append(f"{etiqueta}: una pregunta Nivel 2 no tiene respuestas")
        if motivo not in MOTIVOS:
            errores.append(f"{etiqueta}: motivo tiene que ser uno de {', '.join(MOTIVOS)}")

    vistas: set[tuple[Any, ...]] = set()
    for indice, respuesta in enumerate(respuestas):
        errores.extend(_validar_respuesta(etiqueta, indice, respuesta))
        if isinstance(respuesta, dict):
            # El mismo documento puede repetirse (respuesta en dos capítulos), pero no la
            # misma entrada exacta.
            clave = (
                respuesta.get("documento"),
                json.dumps(respuesta.get("paginas")),
                normalizar(str(respuesta.get("evidencia", ""))),
            )
            if clave in vistas:
                errores.append(f"{etiqueta}: respuestas[{indice}] repite otra entrada igual")
            vistas.add(clave)
    return errores


def validar_esquema(preguntas: Sequence[Pregunta]) -> list[str]:
    """Errores de formato del set. Lista vacía si todo está bien."""
    errores: list[str] = []
    ids: Counter[str] = Counter()
    textos: dict[str, str] = {}
    for posicion, pregunta in enumerate(preguntas, start=1):
        errores.extend(_validar_pregunta(posicion, pregunta))
        id_ = pregunta.get("id")
        if isinstance(id_, str):
            ids[id_] += 1
            if ids[id_] == 2:
                errores.append(f"{id_}: id repetido")
        texto = pregunta.get("pregunta")
        if isinstance(texto, str) and texto.strip():
            clave = clave_pregunta(texto)
            if clave in textos:
                errores.append(f"{id_}: pregunta repetida (igual a {textos[clave]})")
            else:
                textos[clave] = str(id_)
    return errores


def _extractor_de_la_ingesta() -> Extractor:
    from app.services.pdf_extractor import extract_text_from_pdf

    return extract_text_from_pdf


def validar_evidencias(
    preguntas: Sequence[Pregunta],
    carpeta_manuales: Path,
    extraer: Extractor | None = None,
) -> list[str]:
    """Verifica que cada evidencia aparezca (con espacios normalizados) en alguna de sus páginas."""
    extraer = extraer or _extractor_de_la_ingesta()
    paginas_por_documento: dict[str, dict[int, str] | None] = {}
    errores: list[str] = []

    for pregunta in preguntas:
        for respuesta in pregunta.get("respuestas") or []:
            documento = respuesta.get("documento")
            if documento not in paginas_por_documento:
                ruta = carpeta_manuales / str(documento)
                if not ruta.is_file():
                    errores.append(f"no se encontró el manual {ruta}")
                    paginas_por_documento[documento] = None
                else:
                    paginas_por_documento[documento] = {
                        pagina.page_number: normalizar(pagina.text)
                        for pagina in extraer(ruta.read_bytes())
                    }
            paginas = paginas_por_documento[documento]
            if paginas is None:
                continue
            evidencia = normalizar(str(respuesta.get("evidencia", "")))
            numeros = respuesta.get("paginas") or []
            if not any(evidencia in paginas.get(numero, "") for numero in numeros):
                errores.append(
                    f"{pregunta.get('id')}: evidencia no encontrada en {documento} "
                    f"página(s) {numeros}: {evidencia!r}"
                )
    return errores


def _lineas_contador(titulo: str, contador: Counter[Any], orden: Sequence[Any] = ()) -> list[str]:
    claves = [c for c in orden if c in contador] + sorted(
        (c for c in contador if c not in orden), key=str
    )
    return [f"{titulo}:"] + [f"  {clave}: {contador[clave]}" for clave in claves]


def resumen(preguntas: Sequence[Pregunta]) -> str:
    """Totales por nivel, motivo, rol, documento y capítulo, y cantidad de casos trampa."""
    por_nivel = Counter(p.get("nivel") for p in preguntas)
    por_motivo = Counter(p.get("motivo") for p in preguntas if p.get("nivel") == 2)
    por_rol = Counter(p.get("rol") for p in preguntas)
    por_documento: Counter[str] = Counter()
    por_capitulo: Counter[str] = Counter()
    for pregunta in preguntas:
        respuestas = pregunta.get("respuestas") or []
        for documento in {r.get("documento") for r in respuestas}:
            por_documento[documento] += 1
        for capitulo in {f"{r.get('documento')} · {r.get('seccion')}" for r in respuestas}:
            por_capitulo[capitulo] += 1

    orden_capitulos = [
        f"{documento} · {seccion}" for documento, secciones in SECCIONES.items() for seccion in secciones
    ]
    sin_preguntas = [c for c in orden_capitulos if c not in por_capitulo]

    lineas = [f"Total: {len(preguntas)}"]
    lineas += _lineas_contador("Por nivel", por_nivel, NIVELES)
    lineas += _lineas_contador("Nivel 2 por motivo", por_motivo, MOTIVOS)
    lineas += _lineas_contador("Por rol", por_rol, ROLES)
    lineas += _lineas_contador("Preguntas con respuesta en cada documento", por_documento, tuple(SECCIONES))
    lineas += _lineas_contador(
        "Preguntas por capítulo (cada pregunta cuenta en todos los capítulos que cita)",
        por_capitulo,
        orden_capitulos,
    )
    lineas.append(
        "Capítulos sin preguntas: " + (", ".join(sin_preguntas) if sin_preguntas else "ninguno")
    )
    lineas.append(f"Casos trampa: {sum(es_trampa(p) for p in preguntas)}")
    return "\n".join(lineas)


def muestra(preguntas: Sequence[Pregunta], cantidad: int, semilla: int) -> list[Pregunta]:
    """Preguntas al azar (reproducible con la semilla), con Nivel 1 y Nivel 2 en proporción al set."""
    nivel1 = [p for p in preguntas if p.get("nivel") == 1]
    nivel2 = [p for p in preguntas if p.get("nivel") == 2]
    cantidad = min(cantidad, len(preguntas))
    if not nivel1 or not nivel2 or cantidad < 2:
        elegidas = random.Random(semilla).sample(list(preguntas), cantidad)
    else:
        de_nivel2 = round(cantidad * len(nivel2) / len(preguntas))
        de_nivel2 = min(max(de_nivel2, 1), cantidad - 1, len(nivel2))
        de_nivel1 = min(cantidad - de_nivel2, len(nivel1))
        generador = random.Random(semilla)
        elegidas = generador.sample(nivel1, de_nivel1) + generador.sample(nivel2, de_nivel2)
    return sorted(elegidas, key=lambda p: str(p.get("id")))


def _celda(texto: Any) -> str:
    return normalizar(str(texto)).replace("|", "\\|")


def tabla_markdown(preguntas: Sequence[Pregunta]) -> str:
    """Tabla para revisar a mano: dónde está la respuesta (Nivel 1) o el motivo (Nivel 2)."""
    filas = [
        "| Id | Nivel | Rol | Categoría | Pregunta | Respuesta esperada | Notas |",
        "|---|---:|---|---|---|---|---|",
    ]
    for pregunta in preguntas:
        if pregunta.get("nivel") == 1:
            esperado = "; ".join(
                f"{r.get('documento')} p. {', '.join(map(str, r.get('paginas', [])))} "
                f"({r.get('seccion')}): “{r.get('evidencia')}”"
                for r in pregunta.get("respuestas", [])
            )
        else:
            esperado = f"Ticket ({pregunta.get('motivo')})"
        filas.append(
            "| "
            + " | ".join(
                _celda(valor)
                for valor in (
                    pregunta.get("id"),
                    pregunta.get("nivel"),
                    pregunta.get("rol"),
                    pregunta.get("categoria"),
                    pregunta.get("pregunta"),
                    esperado,
                    pregunta.get("notas") or "",
                )
            )
            + " |"
        )
    return "\n".join(filas)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.validar_preguntas",
        description="Valida el set de preguntas de Omint (eval/preguntas_omint.jsonl).",
    )
    parser.add_argument("--archivo", type=Path, default=ARCHIVO_PREGUNTAS, help="JSONL a validar")
    parser.add_argument(
        "--manuales",
        type=Path,
        help="carpeta con los PDF de los manuales: verifica que cada evidencia esté en su página",
    )
    parser.add_argument("--muestra", type=int, help="imprime una tabla Markdown con N preguntas al azar")
    parser.add_argument("--semilla", type=int, default=7, help="semilla de la muestra (por defecto 7)")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    preguntas, errores = leer_preguntas(args.archivo)
    errores += validar_esquema(preguntas)
    if args.manuales is not None:
        errores += validar_evidencias(preguntas, args.manuales)

    print(resumen(preguntas))
    if args.manuales is not None:
        evidencias = sum(len(p.get("respuestas") or []) for p in preguntas)
        print(f"Evidencias verificadas contra los PDF de {args.manuales}: {evidencias}")
    if args.muestra:
        print()
        print(tabla_markdown(muestra(preguntas, args.muestra, args.semilla)))

    print()
    if errores:
        print(f"{len(errores)} error(es):")
        for error in errores:
            print(f"- {error}")
        return 1
    print("Sin errores.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
