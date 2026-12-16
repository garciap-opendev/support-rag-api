"""Tests de integración ligera y mocks para `extract_text_from_pdf` y config."""

from collections.abc import Sequence
import logging

import pytest

from app.config import Settings, settings
from app.services import pdf_extractor
from app.services.pdf_extractor import PageText, PDFWithoutTextError, extract_text_from_pdf


def _escapar_pdf_texto(texto: str) -> str:
    return texto.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _construir_pdf_multipagina(paginas: Sequence[Sequence[str]]) -> bytes:
    """Construye un PDF mínimo válido de N páginas con líneas reales de texto."""
    objetos: list[bytes] = []
    num_paginas = len(paginas)
    # 1: Catalog, 2: Pages, 3: Font, luego pares (Page, Content) por página.
    ids_paginas = [4 + i * 2 for i in range(num_paginas)]
    kids = " ".join(f"{pid} 0 R" for pid in ids_paginas)

    objetos.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objetos.append(f"<< /Type /Pages /Kids [{kids}] /Count {num_paginas} >>".encode("ascii"))
    objetos.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    for idx, lineas in enumerate(paginas):
        page_id = 4 + idx * 2
        content_id = page_id + 1
        objetos.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {content_id} 0 R /Resources << /Font << /F1 3 0 R >> >> >>".encode("ascii")
        )
        comandos = ["BT /F1 12 Tf 50 750 Td 18 TL"]
        for linea in lineas:
            comandos.append(f"({_escapar_pdf_texto(linea)}) '")
        comandos.append("ET")
        stream = " ".join(comandos).encode("latin-1")
        objetos.append(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream"
        )

    salida = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj_id, cuerpo in enumerate(objetos, start=1):
        offsets.append(len(salida))
        salida.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        salida.extend(cuerpo)
        salida.extend(b"\nendobj\n")

    xref_pos = len(salida)
    salida.extend(f"xref\n0 {len(objetos) + 1}\n".encode("ascii"))
    salida.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        salida.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    salida.extend(
        f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(salida)


def test_pdf_limpiar_repetidos_default_true_y_configurable_por_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert settings.pdf_limpiar_repetidos is True

    monkeypatch.setenv("PDF_LIMPIAR_REPETIDOS", "false")
    cfg = Settings(_env_file=None)
    assert cfg.pdf_limpiar_repetidos is False


def test_extract_text_from_pdf_limpia_pie_y_numero_de_punta_a_punta(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "pdf_limpiar_repetidos", True)
    pie = "Manual tecnico - version 2.0 - 01/05/2026"
    pdf_bytes = _construir_pdf_multipagina(
        [
            ["Portada del manual"],
            ["Contenido pagina dos.", pie, "1 / 4"],
            ["Contenido pagina tres.", pie, "2 / 4"],
            ["Contenido pagina cuatro.", pie, "3 / 4"],
            ["Contenido pagina cinco.", pie, "4 / 4"],
        ]
    )

    with caplog.at_level(logging.INFO, logger=pdf_extractor.__name__):
        paginas = extract_text_from_pdf(pdf_bytes)

    assert paginas == [
        PageText(page_number=1, text="Portada del manual"),
        PageText(page_number=2, text="Contenido pagina dos."),
        PageText(page_number=3, text="Contenido pagina tres."),
        PageText(page_number=4, text="Contenido pagina cuatro."),
        PageText(page_number=5, text="Contenido pagina cinco."),
    ]
    mensajes = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert "Limpieza PDF paginas=5 limpiadas=4 lineas_repetidas=1 numero_pagina=si" in mensajes
    assert all("Contenido pagina" not in m and pie not in m for m in mensajes)


def test_extract_text_from_pdf_con_bandera_false_devuelve_texto_sin_limpiar(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pie = "Manual tecnico - version 2.0 - 01/05/2026"
    pdf_bytes = _construir_pdf_multipagina(
        [
            ["Contenido uno.", pie, "1 / 4"],
            ["Contenido dos.", pie, "2 / 4"],
            ["Contenido tres.", pie, "3 / 4"],
            ["Contenido cuatro.", pie, "4 / 4"],
        ]
    )

    monkeypatch.setattr(settings, "pdf_limpiar_repetidos", False)
    with caplog.at_level(logging.INFO, logger=pdf_extractor.__name__):
        paginas = extract_text_from_pdf(pdf_bytes)

    assert paginas == [
        PageText(page_number=1, text=f"Contenido uno. {pie} 1 / 4"),
        PageText(page_number=2, text=f"Contenido dos. {pie} 2 / 4"),
        PageText(page_number=3, text=f"Contenido tres. {pie} 3 / 4"),
        PageText(page_number=4, text=f"Contenido cuatro. {pie} 4 / 4"),
    ]
    assert not any("Limpieza PDF" in r.getMessage() for r in caplog.records)


def test_extract_text_from_pdf_menos_de_tres_paginas_no_limpia(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "pdf_limpiar_repetidos", True)
    pie = "Pie repetido"
    pdf_bytes = _construir_pdf_multipagina(
        [
            ["Pagina uno.", pie, "1 / 2"],
            ["Pagina dos.", pie, "2 / 2"],
        ]
    )

    paginas = extract_text_from_pdf(pdf_bytes)

    assert paginas == [
        PageText(page_number=1, text=f"Pagina uno. {pie} 1 / 2"),
        PageText(page_number=2, text=f"Pagina dos. {pie} 2 / 2"),
    ]


class _PaginaFakeLayoutRoto:
    def __init__(self, texto: str, fallar_layout: bool = False) -> None:
        self._texto = texto
        self._fallar_layout = fallar_layout

    def extract_text(self, extraction_mode: str = "plain") -> str:
        if extraction_mode == "layout" and self._fallar_layout:
            raise RuntimeError("error simulado en layout")
        return self._texto


class _ReaderFake:
    def __init__(self, paginas: list[_PaginaFakeLayoutRoto]) -> None:
        self.pages = paginas


def test_extract_text_from_pdf_si_layout_falla_sigue_sin_limpieza_y_loguea_warning(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "pdf_limpiar_repetidos", True)
    paginas_fake = [
        _PaginaFakeLayoutRoto("Texto secreto uno. Pie fijo 1 / 3"),
        _PaginaFakeLayoutRoto("Texto secreto dos. Pie fijo 2 / 3", fallar_layout=True),
        _PaginaFakeLayoutRoto("Texto secreto tres. Pie fijo 3 / 3"),
    ]
    monkeypatch.setattr(pdf_extractor, "PdfReader", lambda _bio: _ReaderFake(paginas_fake))

    with caplog.at_level(logging.WARNING, logger=pdf_extractor.__name__):
        paginas = extract_text_from_pdf(b"%PDF-1.4 simulado")

    assert paginas == [
        PageText(page_number=1, text="Texto secreto uno. Pie fijo 1 / 3"),
        PageText(page_number=2, text="Texto secreto dos. Pie fijo 2 / 3"),
        PageText(page_number=3, text="Texto secreto tres. Pie fijo 3 / 3"),
    ]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "pagina=2" in warnings[0]
    assert "RuntimeError" in warnings[0]
    assert "Texto secreto" not in warnings[0]


def test_extract_text_from_pdf_todas_las_paginas_vacias_tras_limpiar_lanza_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "pdf_limpiar_repetidos", True)
    pie = "Solo pie repetido"
    pdf_bytes = _construir_pdf_multipagina([[pie], [pie], [pie]])

    with pytest.raises(PDFWithoutTextError):
        extract_text_from_pdf(pdf_bytes)
