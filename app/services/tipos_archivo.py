"""Tipos de archivo aceptados por la ingesta (MVP1: .pdf y .md, decidido en el issue #1).

El tipo se decide por la extensión del nombre (sin importar mayúsculas) y se confirma
por el contenido. El Content-Type que manda el cliente no se usa.
"""

from enum import StrEnum
from pathlib import PurePath

from app.services.md_extractor import InvalidMDError
from app.services.pdf_extractor import InvalidPDFError


class TipoArchivo(StrEnum):
    PDF = "pdf"
    MD = "md"


EXTENSIONES_PERMITIDAS: dict[str, TipoArchivo] = {
    ".pdf": TipoArchivo.PDF,
    ".md": TipoArchivo.MD,
}

MENSAJE_TIPO_NO_PERMITIDO = "Tipo de archivo no permitido. Se aceptan .pdf y .md."


class TipoNoPermitidoError(Exception):
    """La extensión del archivo no está entre las permitidas."""

    def __init__(self) -> None:
        super().__init__(MENSAJE_TIPO_NO_PERMITIDO)


def detectar_tipo(filename: str) -> TipoArchivo:
    """Tipo según la extensión del nombre; TipoNoPermitidoError si no es .pdf ni .md."""
    extension = PurePath(filename.strip()).suffix.lower()
    try:
        return EXTENSIONES_PERMITIDAS[extension]
    except KeyError:
        raise TipoNoPermitidoError() from None


def validar_contenido(tipo: TipoArchivo, contenido: bytes) -> None:
    """Confirma que el contenido corresponde al tipo.

    - PDF: tiene que empezar con `%PDF-` (si no, InvalidPDFError).
    - MD: tiene que ser UTF-8 válido y sin bytes nulos (si no, InvalidMDError).
    """
    if tipo is TipoArchivo.PDF:
        if not contenido.startswith(b"%PDF-"):
            raise InvalidPDFError("El archivo no es un PDF válido.")
        return

    if b"\x00" in contenido:
        raise InvalidMDError("El archivo .md no es texto UTF-8 válido.")
    try:
        contenido.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidMDError("El archivo .md no es texto UTF-8 válido.") from exc
