from dataclasses import dataclass

from app.services.pdf_extractor import PageText


@dataclass(frozen=True)
class TextChunk:
    """Chunked text fragment with sequential index and source page number."""

    chunk_index: int
    page_number: int
    content: str


def _find_chunk_end(text: str, start: int, chunk_size: int) -> tuple[int, bool]:
    """Return `(end_index, is_hard_cut)` for a chunk starting at `start`.

    Searches backwards for the last whitespace character within `chunk_size`
    so words are not split in half. Falls back to a hard cut at `start + chunk_size`
    only when a single word exceeds `chunk_size`.
    """
    text_len = len(text)
    max_end = start + chunk_size
    if max_end >= text_len:
        return text_len, False

    if text[max_end].isspace():
        end = max_end
        while end > start and text[end - 1].isspace():
            end -= 1
        return end, False

    for index in range(max_end - 1, start - 1, -1):
        if text[index].isspace():
            end = index
            while end > start and text[end - 1].isspace():
                end -= 1
            if end > start:
                return end, False
            break

    return max_end, True


def _advance_to_next_word(text: str, pos: int) -> int:
    """Advance from `pos` past the current token and any following whitespace."""
    text_len = len(text)
    while pos < text_len and not text[pos].isspace():
        pos += 1
    while pos < text_len and text[pos].isspace():
        pos += 1
    return pos


def _find_next_start(
    text: str,
    start: int,
    end: int,
    is_hard_cut: bool,
    chunk_size: int,
    chunk_overlap: int,
) -> int:
    """Compute the starting index of the next chunk while preserving word boundaries."""
    text_len = len(text)

    if chunk_overlap == 0:
        next_start = end
        while next_start < text_len and text[next_start].isspace():
            next_start += 1
        return next_start

    if is_hard_cut:
        return end - chunk_overlap

    candidate = max(end - chunk_overlap, start + 1)
    if candidate < text_len:
        if text[candidate].isspace():
            while candidate < text_len and text[candidate].isspace():
                candidate += 1
        elif candidate > 0 and not text[candidate - 1].isspace():
            candidate = _advance_to_next_word(text, candidate)

    while candidate < end:
        next_end, _ = _find_chunk_end(text, candidate, chunk_size)
        if next_end > end:
            return candidate
        candidate = _advance_to_next_word(text, candidate)

    while candidate < text_len and text[candidate].isspace():
        candidate += 1
    return candidate


def chunk_pages(
    pages: list[PageText],
    chunk_size: int,
    chunk_overlap: int,
) -> list[TextChunk]:
    """Split extracted pages into overlapping text chunks without cutting words."""
    if chunk_size <= 0:
        raise ValueError("chunk_size debe ser mayor que 0.")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap debe cumplir 0 <= chunk_overlap < chunk_size.")

    chunks: list[TextChunk] = []
    chunk_index = 0

    for page in pages:
        text = page.text.strip()
        text_len = len(text)
        start = 0

        while start < text_len:
            while start < text_len and text[start].isspace():
                start += 1
            if start >= text_len:
                break

            end, is_hard_cut = _find_chunk_end(text, start, chunk_size)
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

            start = _find_next_start(
                text=text,
                start=start,
                end=end,
                is_hard_cut=is_hard_cut,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
            )

    return chunks
