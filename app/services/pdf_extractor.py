from dataclasses import dataclass
import io
import logging

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.config import settings
from app.services.limpieza_pdf import MIN_PAGINAS_LIMPIEZA, limpiar_repetidos

logger = logging.getLogger(__name__)


class InvalidPDFError(Exception):
    """Raised when the provided file is not a valid or readable PDF."""


class PDFExtractionError(Exception):
    """Raised when text cannot be extracted from the PDF."""


class PDFWithoutTextError(PDFExtractionError):
    """Raised when the PDF is readable but contains no extractable text (client input issue)."""


@dataclass(frozen=True)
class PageText:
    """Extracted text content for a single PDF page."""

    page_number: int
    text: str


def extract_text_from_pdf(file_bytes: bytes) -> list[PageText]:
    """Validate PDF bytes and return non-empty page texts numbered from 1."""
    if not file_bytes or not file_bytes.startswith(b"%PDF-"):
        raise InvalidPDFError("El archivo no es un PDF válido.")

    try:
        reader = PdfReader(io.BytesIO(file_bytes))
        total_pages = len(reader.pages)
        usar_limpieza = settings.pdf_limpiar_repetidos and total_pages >= MIN_PAGINAS_LIMPIEZA

        if not usar_limpieza:
            pages: list[PageText] = []
            for page_number, page in enumerate(reader.pages, start=1):
                raw_text = page.extract_text() or ""
                cleaned_text = " ".join(raw_text.split())
                if cleaned_text:
                    pages.append(PageText(page_number=page_number, text=cleaned_text))
        else:
            paginas_extraidas: list[tuple[str, list[str]]] = []
            layout_ok = True
            for page_number, page in enumerate(reader.pages, start=1):
                raw_text = page.extract_text() or ""
                lineas_layout: list[str] = []
                if layout_ok:
                    try:
                        layout_text = page.extract_text(extraction_mode="layout") or ""
                        lineas_layout = [
                            linea.strip()
                            for linea in layout_text.splitlines()
                            if linea.strip()
                        ]
                    except Exception as exc:
                        logger.warning(
                            "Limpieza PDF omitida por error en modo layout (pagina=%d error=%s)",
                            page_number,
                            type(exc).__name__,
                        )
                        layout_ok = False
                paginas_extraidas.append((raw_text, lineas_layout))

            if layout_ok:
                resultado = limpiar_repetidos(paginas_extraidas)
                logger.info(
                    "Limpieza PDF paginas=%d limpiadas=%d lineas_repetidas=%d numero_pagina=%s",
                    resultado.paginas_totales,
                    resultado.paginas_limpiadas,
                    resultado.lineas_repetidas,
                    "si" if resultado.numero_pagina else "no",
                )
                pages = [
                    PageText(page_number=numero, text=texto)
                    for numero, texto in resultado.paginas
                ]
            else:
                pages = [
                    PageText(page_number=numero, text=colapsado)
                    for numero, (raw_text, _) in enumerate(paginas_extraidas, start=1)
                    if (colapsado := " ".join(raw_text.split()))
                ]
    except PdfReadError as exc:
        raise InvalidPDFError("El archivo PDF está corrupto o no se puede leer.") from exc
    except Exception as exc:
        raise PDFExtractionError("Error al extraer texto del PDF.") from exc

    if not pages:
        raise PDFWithoutTextError("El PDF no contiene texto extraíble.")

    return pages
