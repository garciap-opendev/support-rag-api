from dataclasses import dataclass

from app.services.pdf_extractor import PageText


@dataclass(frozen=True)
class TextChunk:
    """Chunked text fragment with sequential index and source page number."""

    chunk_index: int
    page_number: int
    content: str


def chunk_pages(
    pages: list[PageText],
    chunk_size: int,
    chunk_overlap: int,
) -> list[TextChunk]:
    """Split extracted pages into overlapping text chunks."""
    if chunk_size <= 0:
        raise ValueError("chunk_size debe ser mayor que 0.")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap debe cumplir 0 <= chunk_overlap < chunk_size.")

    step = chunk_size - chunk_overlap
    chunks: list[TextChunk] = []
    chunk_index = 0

    for page in pages:
        text = page.text.strip()
        text_len = len(text)
        start = 0

        while start < text_len:
            end = start + chunk_size
            content = text[start:end].strip()
            if content:
                chunks.append(
                    TextChunk(
                        chunk_index=chunk_index,
                        page_number=page.page_number,
                        content=content,
                    )
                )
                chunk_index += 1
            if end >= text_len:
                break
            start += step

    return chunks
