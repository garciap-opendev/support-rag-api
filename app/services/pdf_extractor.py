from dataclasses import dataclass
import io

from pypdf import PdfReader
from pypdf.errors import PdfReadError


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
        pages: list[PageText] = []
        for page_number, page in enumerate(reader.pages, start=1):
            raw_text = page.extract_text() or ""
            cleaned_text = " ".join(raw_text.split())
            if cleaned_text:
                pages.append(PageText(page_number=page_number, text=cleaned_text))
    except PdfReadError as exc:
        raise InvalidPDFError("El archivo PDF está corrupto o no se puede leer.") from exc
    except Exception as exc:
        raise PDFExtractionError("Error al extraer texto del PDF.") from exc

    if not pages:
        raise PDFWithoutTextError("El PDF no contiene texto extraíble.")

    return pages
