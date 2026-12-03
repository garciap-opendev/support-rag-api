"""Tests de lectura UTF-8 y fragmentación por secciones `##` para archivos `.md` (#7)."""

import hashlib
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.models import Chunk, Document
from app.services.chunker import chunk_pages
from app.services.ingestion import ingest_markdown_document
from app.services.md_extractor import (
    InvalidMDError,
    MDWithoutTextError,
    extract_text_from_md,
)


def _configurar_db_para_insert(db_falsa: MagicMock) -> list[Document]:
    """Captura el Document agregado y asigna UUID en `flush`, simulando SQLAlchemy."""
    documentos: list[Document] = []

    def _add(obj: object) -> None:
        if isinstance(obj, Document):
            documentos.append(obj)

    def _flush() -> None:
        for doc in documentos:
            if doc.id is None:
                doc.id = uuid4()

    db_falsa.scalar.return_value = None
    db_falsa.add.side_effect = _add
    db_falsa.flush.side_effect = _flush
    return documentos


# --- Decodificación UTF-8 y validación --------------------------------------------


def test_md_conserva_utf8_tildes_enie_y_bom() -> None:
    """Lee UTF-8 (con o sin BOM) conservando tildes, ñ, Ñ y signos especiales."""
    contenido = (
        "\ufeff# Guía de configuración básica\r\n\r\n"
        "¿Cómo añadir una contraseña en español? Usá ñ, Ñ, á, é, í, ó, ú y ü.\r\n"
    ).encode("utf-8")

    paginas = extract_text_from_md(contenido)

    assert len(paginas) == 1
    assert paginas[0].page_number == 1
    assert not paginas[0].text.startswith("\ufeff")
    assert "\r" not in paginas[0].text
    assert "¿Cómo añadir una contraseña en español? Usá ñ, Ñ, á, é, í, ó, ú y ü." in paginas[0].text


@pytest.mark.parametrize("contenido", [b"\xff\xfe texto roto", b"# Titulo\x00binario"])
def test_md_rechaza_utf8_invalido_o_bytes_nulos(contenido: bytes) -> None:
    """Rechaza bytes que no son UTF-8 válido o contienen \\x00 con InvalidMDError."""
    with pytest.raises(InvalidMDError):
        extract_text_from_md(contenido)


# --- Contenido vacío o solo espacios ----------------------------------------------


@pytest.mark.parametrize("contenido", [b"", b"   \n\t\r\n  ", "\ufeff   \n ".encode("utf-8")])
def test_md_vacio_o_solo_espacios_devuelve_lista_vacia(contenido: bytes) -> None:
    """Un .md vacío o con solo espacios/saltos de línea devuelve []."""
    assert extract_text_from_md(contenido) == []


def test_ingesta_md_solo_espacios_lanza_md_without_text_error(
    db_falsa: MagicMock,
) -> None:
    """ingest_markdown_document lanza MDWithoutTextError (no PDFWithoutTextError) si no hay texto."""
    db_falsa.scalar.return_value = None

    with pytest.raises(MDWithoutTextError, match=r"\.md"):
        ingest_markdown_document(
            db=db_falsa,
            client_id="omint",
            filename="vacio.md",
            file_bytes=b"   \n\t\n  ",
        )

    db_falsa.commit.assert_not_called()


def test_post_documents_md_solo_espacios_devuelve_400_empty_file(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
) -> None:
    """POST /api/documents con .md solo de espacios responde 400 EMPTY_FILE sin mencionar PDF."""
    db_falsa.scalar.return_value = None

    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("espacios.md", b"   \n\t\r\n  ", "text/markdown")},
    )

    assert respuesta.status_code == 400
    cuerpo = respuesta.json()
    assert cuerpo["error"] == "EMPTY_FILE"
    assert "PDF" not in cuerpo["mensaje"]
    assert ".md" in cuerpo["mensaje"]
    db_falsa.commit.assert_not_called()


# --- Separación por secciones ## --------------------------------------------------


def test_md_separa_multiples_secciones_h2_sin_intro() -> None:
    """Separa cada sección `##` con page_number correlativo y conserva subsecciones `###`."""
    contenido = (
        "## Instalación\n\n"
        "Ejecutá `docker compose up`.\n\n"
        "### Requisitos\n\n"
        "Docker Desktop instalado.\n\n"
        "## Configuración\n\n"
        "Copiá `.env.example` a `.env`.\n\n"
        "## Solución de problemas\n\n"
        "Revisá los logs del contenedor.\n"
    ).encode("utf-8")

    paginas = extract_text_from_md(contenido)

    assert [p.page_number for p in paginas] == [1, 2, 3]
    assert paginas[0].text.startswith("## Instalación")
    assert "### Requisitos" in paginas[0].text
    assert paginas[1].text == "## Configuración\n\nCopiá `.env.example` a `.env`."
    assert paginas[2].text == "## Solución de problemas\n\nRevisá los logs del contenedor."


def test_md_mantiene_introduccion_previa_al_primer_h2() -> None:
    """Si hay texto antes del primer `##`, queda como sección 1 y los `##` siguen desde 2."""
    contenido = (
        "# Manual de soporte\n\n"
        "Introducción general para el equipo de atención.\n\n"
        "## Primer paso\n\n"
        "Verificar credenciales.\n\n"
        "## Segundo paso\n\n"
        "Consultar historial.\n"
    ).encode("utf-8")

    paginas = extract_text_from_md(contenido)

    assert [p.page_number for p in paginas] == [1, 2, 3]
    assert paginas[0].text == "# Manual de soporte\n\nIntroducción general para el equipo de atención."
    assert paginas[1].text == "## Primer paso\n\nVerificar credenciales."
    assert paginas[2].text == "## Segundo paso\n\nConsultar historial."


def test_md_sin_encabezados_h2_devuelve_una_sola_seccion() -> None:
    """Un .md sin `##` (aunque tenga `#` o `###`) se devuelve completo como sección 1."""
    contenido = (
        "# Preguntas frecuentes\n\n"
        "### Horarios\n\n"
        "Lunes a viernes de 9 a 18 hs.\n"
    ).encode("utf-8")

    paginas = extract_text_from_md(contenido)

    assert len(paginas) == 1
    assert paginas[0].page_number == 1
    assert "# Preguntas frecuentes" in paginas[0].text
    assert "### Horarios" in paginas[0].text


def test_md_no_divide_por_h2_dentro_de_bloque_de_codigo() -> None:
    """Comentarios `##` dentro de bloques ``` o ~~~ no crean secciones falsas."""
    contenido = (
        "## Instalación\n\n"
        "```bash\n"
        "## Comentario dentro de bash\n"
        "docker compose up --build\n"
        "```\n\n"
        "## Uso\n\n"
        "~~~python\n"
        "## Comentario dentro de python\n"
        "print('hola')\n"
        "~~~\n"
    ).encode("utf-8")

    paginas = extract_text_from_md(contenido)

    assert [p.page_number for p in paginas] == [1, 2]
    assert "## Comentario dentro de bash" in paginas[0].text
    assert "## Comentario dentro de python" in paginas[1].text


# --- Interacción con chunk_pages --------------------------------------------------


def test_md_seccion_larga_respeta_chunk_size_overlap_y_no_corta_palabras() -> None:
    """Una sección `##` larga se divide respetando chunk_size/chunk_overlap sin cortar palabras."""
    palabras = [f"palabra{i:02d}" for i in range(1, 26)]
    seccion_larga = "## Detalle técnico\n\n" + " ".join(palabras)
    seccion_corta = "## Cierre\n\nGracias por consultar la documentación."
    contenido = f"{seccion_larga}\n\n{seccion_corta}".encode("utf-8")

    paginas = extract_text_from_md(contenido)
    assert [p.page_number for p in paginas] == [1, 2]

    chunks = chunk_pages(paginas, chunk_size=80, chunk_overlap=20)

    chunks_s1 = [c for c in chunks if c.page_number == 1]
    chunks_s2 = [c for c in chunks if c.page_number == 2]

    assert len(chunks_s1) > 1
    assert len(chunks_s2) == 1
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))

    # Ningún chunk supera chunk_size ni parte una palabra `palabraXX` por la mitad.
    tokens_validos = set(palabras) | {"##", "Detalle", "técnico"}
    for chunk in chunks_s1:
        assert len(chunk.content) <= 80
        for token in chunk.content.split():
            assert token in tokens_validos

    # Verifica solapamiento entre chunks consecutivos de la sección larga.
    tokens_primero = set(chunks_s1[0].content.split())
    tokens_segundo = set(chunks_s1[1].content.split())
    assert tokens_primero & tokens_segundo

    # La sección 2 queda separada y completa en su propio chunk.
    assert chunks_s2[0].content == seccion_corta


# --- Integración con ingesta de .md -----------------------------------------------


def test_ingesta_md_con_secciones_h2_persiste_documento_y_chunks_por_seccion(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
) -> None:
    """POST /api/documents con .md multiparte guarda content completo y chunks por sección `##`."""
    documentos = _configurar_db_para_insert(db_falsa)
    md_bytes = (
        "# Manual de atención\n\n"
        "Resumen inicial.\n\n"
        "## Reintegros médicos\n\n"
        "Presentar factura electrónica con número de afiliado.\n\n"
        "## Contraseñas y accesos\n\n"
        "Restablecé tu contraseña desde el portal en español.\n"
    ).encode("utf-8")

    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("omint"),
        files={"file": ("manual_atencion.md", md_bytes, "text/markdown")},
    )

    assert respuesta.status_code == 201
    cuerpo = respuesta.json()
    assert cuerpo["chunksCount"] == 3
    assert cuerpo["alreadyIndexed"] is False

    assert len(documentos) == 1
    doc = documentos[0]
    assert doc.filename == "manual_atencion.md"
    assert doc.file_hash == hashlib.sha256(md_bytes).hexdigest()
    assert doc.source == "upload"
    assert "## Reintegros médicos" in doc.content
    assert "contraseña" in doc.content

    chunk_rows = db_falsa.add_all.call_args.args[0]
    assert len(chunk_rows) == 3
    assert all(isinstance(chunk, Chunk) for chunk in chunk_rows)
    assert [chunk.page_number for chunk in chunk_rows] == [1, 2, 3]
    assert [chunk.chunk_index for chunk in chunk_rows] == [0, 1, 2]
    assert chunk_rows[0].content.startswith("# Manual de atención")
    assert chunk_rows[1].content.startswith("## Reintegros médicos")
    assert chunk_rows[2].content.startswith("## Contraseñas y accesos")
    assert all(len(chunk.embedding) == 384 for chunk in chunk_rows)
    db_falsa.commit.assert_called_once()
