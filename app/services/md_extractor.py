"""Lectura del texto de archivos .md.

LECTOR MÍNIMO (#6): decodifica UTF-8 y devuelve todo el texto como una sola página.
El issue #7 (Felipe) reemplaza el cuerpo de `extract_text_from_md` por el lector
definitivo (limpiar la sintaxis markdown, partir por títulos, etc.), manteniendo la
firma: recibe los bytes y devuelve `list[PageText]`, igual que `extract_text_from_pdf`.
El endpoint y la ingesta no necesitan cambios cuando eso pase.
"""

from app.services.pdf_extractor import PageText


class InvalidMDError(Exception):
    """El archivo .md no es texto UTF-8 válido (por ejemplo, es binario)."""


def extract_text_from_md(file_bytes: bytes) -> list[PageText]:
    """Devuelve el texto del .md como una única página; lista vacía si no tiene texto."""
    try:
        texto = file_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidMDError("El archivo .md no es texto UTF-8 válido.") from exc
    if "\x00" in texto:
        raise InvalidMDError("El archivo .md no es texto UTF-8 válido.")

    texto = texto.strip()
    return [PageText(page_number=1, text=texto)] if texto else []
