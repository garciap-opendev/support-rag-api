"""Lectura y separación por secciones `##` de archivos Markdown (`.md`)."""

import re

from app.services.pdf_extractor import PageText

_H2_RE = re.compile(r"^\s{0,3}##(?:\s+|$)")
_FENCE_OPEN_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")


class InvalidMDError(Exception):
    """El archivo .md no es texto UTF-8 válido (por ejemplo, es binario)."""


class MDWithoutTextError(Exception):
    """El archivo .md es UTF-8 válido pero no contiene texto para indexar."""


def _es_cierre_bloque_codigo(linea: str, caracter: str, largo: int) -> bool:
    """Devuelve True si `linea` cierra un bloque fenced con `caracter` de al menos `largo`."""
    patron = rf"^\s{{0,3}}{re.escape(caracter)}{{{largo},}}\s*$"
    return re.match(patron, linea) is not None


def _dividir_por_secciones_h2(texto: str) -> list[str]:
    """Separa un texto Markdown por encabezados `##`, ignorando bloques de código fenced."""
    secciones: list[str] = []
    lineas_actuales: list[str] = []
    fence_char: str | None = None
    fence_len = 0

    for linea in texto.split("\n"):
        if fence_char is not None:
            lineas_actuales.append(linea)
            if _es_cierre_bloque_codigo(linea, fence_char, fence_len):
                fence_char = None
                fence_len = 0
            continue

        match_fence = _FENCE_OPEN_RE.match(linea)
        if match_fence is not None:
            fence_token = match_fence.group(1)
            fence_char = fence_token[0]
            fence_len = len(fence_token)
            lineas_actuales.append(linea)
            continue

        if _H2_RE.match(linea):
            seccion_previa = "\n".join(lineas_actuales).strip()
            if seccion_previa:
                secciones.append(seccion_previa)
            lineas_actuales = [linea]
        else:
            lineas_actuales.append(linea)

    ultima_seccion = "\n".join(lineas_actuales).strip()
    if ultima_seccion:
        secciones.append(ultima_seccion)

    return secciones


def extract_text_from_md(file_bytes: bytes) -> list[PageText]:
    """Decodifica un `.md` en UTF-8 y lo divide en secciones `##` numeradas desde 1.

    - Conserva tildes, `ñ` y caracteres especiales (`utf-8-sig`).
    - Rechaza bytes nulos (`\\x00`) o UTF-8 inválido con `InvalidMDError`.
    - Devuelve `[]` si el archivo está vacío o solo contiene espacios/saltos de línea.
    - Si no hay encabezados `##`, devuelve el documento completo como sección `1`.
    """
    try:
        texto = file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidMDError("El archivo .md no es texto UTF-8 válido.") from exc
    if "\x00" in texto:
        raise InvalidMDError("El archivo .md no es texto UTF-8 válido.")

    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    if not texto.strip():
        return []

    secciones = _dividir_por_secciones_h2(texto)
    return [
        PageText(page_number=indice, text=seccion)
        for indice, seccion in enumerate(secciones, start=1)
    ]
