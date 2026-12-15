"""Tests unitarios del filtro de preguntas sin sentido y chequeo léxico."""

import json
from pathlib import Path

import pytest

from app.services.filtro_pregunta import (
    MAX_CONSONANTES_SEGUIDAS,
    PROPORCION_MAXIMA_BASURA,
    STOPWORDS,
    es_pregunta_sin_sentido,
    hay_coincidencia_lexica,
)

_RAIZ_REPO = Path(__file__).resolve().parent.parent
_PREGUNTAS_OMINT = _RAIZ_REPO / "eval" / "preguntas_omint.jsonl"
_PREGUNTAS_EXTRA = _RAIZ_REPO / "eval" / "preguntas_extra.jsonl"

_CATEGORIAS_CON_EVIDENCIA = frozenset({"respondible", "mezclada_con_ruido", "repo_md"})


# --- es_pregunta_sin_sentido -------------------------------------------------------------


@pytest.mark.parametrize(
    "pregunta",
    [
        "asca dwefgh6h .pñ.p 123'12l'0xlasxp´ñ{ .{.{ñ,{ñ,ñ",
        "asdfghjkl",
        "...... ??? !!!",
        "123 456",
        "zzzzz xxxxx ???",
        "a e o y",
    ],
    ids=[
        "basura_del_contexto",
        "consonantes_seguidas",
        "solo_puntuacion",
        "solo_numeros",
        "cinco_consonantes_sin_vocal",
        "solo_una_letra",
    ],
)
def test_es_pregunta_sin_sentido_detecta_basura(pregunta: str) -> None:
    """Rechaza teclado aporreado, solo puntuación, solo números o tokens sin texto reconocible."""
    assert es_pregunta_sin_sentido(pregunta) is True


@pytest.mark.parametrize(
    "pregunta",
    [
        "¿Cómo cargo un débito?",
        "hasta cuantos megas puede pesar un adjunto",
        "¿qué es ZETA-42?",
        "e-mail del supervisor",
        "hola",
        "¿PDF o CSV?",
        "¿bajar PDF y CSV?",
        "¿qué es M2 y SOLAR77?",
    ],
    ids=[
        "pregunta_con_tildes",
        "pregunta_sin_signos",
        "codigo_con_guion",
        "palabra_con_guion",
        "saludo_simple",
        "solo_siglas_cortas",
        "palabra_y_siglas_cortas",
        "codigos_alfanumericos",
    ],
)
def test_es_pregunta_sin_sentido_acepta_preguntas_validas_y_siglas(pregunta: str) -> None:
    """Acepta preguntas en español, códigos, palabras con guion y siglas cortas sin vocales."""
    assert es_pregunta_sin_sentido(pregunta) is False


def test_regresion_preguntas_reales_con_evidencia_no_son_sin_sentido() -> None:
    """Ninguna pregunta real que espera evidencia en los sets JSONL puede marcarse sin sentido."""
    fallos: list[str] = []

    for linea in _PREGUNTAS_OMINT.read_text(encoding="utf-8").splitlines():
        if not linea.strip():
            continue
        item = json.loads(linea)
        if item.get("nivel") == 1:
            if es_pregunta_sin_sentido(item["pregunta"]):
                fallos.append(item["id"])

    for linea in _PREGUNTAS_EXTRA.read_text(encoding="utf-8").splitlines():
        if not linea.strip():
            continue
        item = json.loads(linea)
        espera = bool(item.get("espera_evidencia"))
        categoria = item.get("categoria")
        if espera or (categoria in _CATEGORIAS_CON_EVIDENCIA and espera):
            if es_pregunta_sin_sentido(item["pregunta"]):
                fallos.append(item["id"])

    assert fallos == [], f"Preguntas con evidencia marcadas sin sentido: {fallos}"


def test_constantes_modulo_filtro_pregunta() -> None:
    """Expone las constantes con nombre y un frozenset de stopwords en minúsculas sin tildes."""
    assert PROPORCION_MAXIMA_BASURA == 0.5
    assert MAX_CONSONANTES_SEGUIDAS == 4
    assert isinstance(STOPWORDS, frozenset)
    assert all(w == w.lower() and w.isascii() and len(w) >= 4 for w in STOPWORDS)


# --- hay_coincidencia_lexica -------------------------------------------------------------


def test_coincidencia_lexica_raices_y_tildes() -> None:
    """Coincide por raíz de 5 letras ignorando tildes (`debito` / `débitos`, `adjunto` / `adjuntar`)."""
    assert hay_coincidencia_lexica(
        "como cargo un debito?",
        ["En el bloque Débitos, elegí el motivo correspondiente."],
    ) is True
    assert hay_coincidencia_lexica(
        "¿cómo puedo adjuntar un archivo?",
        ["Cada adjunto admite hasta 10 MB."],
    ) is True


def test_coincidencia_lexica_rechaza_basura_contra_pie_de_pagina() -> None:
    """No coincide 'asca' contra el pie de página típico de un PDF."""
    assert hay_coincidencia_lexica(
        "asca",
        ["Manual de usuario · versión 3.0 · 17/11/2026 10 / 17"],
    ) is False


def test_coincidencia_lexica_solo_stopwords_devuelve_false() -> None:
    """Una pregunta compuesta solo por stopwords y palabras cortas devuelve False."""
    assert hay_coincidencia_lexica(
        "hola, como hago para esto gracias",
        ["hola como hago para esto gracias"],
    ) is False


def test_coincidencia_lexica_numeros_y_separador_de_miles() -> None:
    """Compara números completos y normaliza separadores de miles (`2.000` <-> `2000`)."""
    assert hay_coincidencia_lexica("¿admite 2000?", ["El archivo admite hasta 2000 filas."]) is True
    assert hay_coincidencia_lexica("2000 filas", ["hasta 2.000 filas"]) is True
    assert hay_coincidencia_lexica("¿límite de 2000?", ["El censo admite hasta 2.000 registros."]) is True
    assert hay_coincidencia_lexica("¿límite de 2,000?", ["El censo admite hasta 2000 registros."]) is True
    assert hay_coincidencia_lexica("¿límite de 2000?", ["El censo admite hasta 3000 registros."]) is False


def test_coincidencia_lexica_siglas_en_mayusculas_y_sin_vocales() -> None:
    """Reconoce siglas en mayúsculas (2-5 letras) y siglas sin vocales (2-4 letras) por match exacto."""
    assert hay_coincidencia_lexica("¿qué es el DNI?", ["DNI del paciente"]) is True
    assert hay_coincidencia_lexica("¿qué es el DNI?", ["El dni se consulta en la ficha."]) is True
    assert hay_coincidencia_lexica("¿qué es el DNI?", ["Sin dato en el campo."]) is False

    assert hay_coincidencia_lexica("¿puedo subir PDF?", ["Adjuntá un PDF"]) is True
    assert hay_coincidencia_lexica("¿puedo subir pdf?", ["Adjuntá un PDF"]) is True
    assert hay_coincidencia_lexica("¿cómo exporto a csv?", ["Descargá el archivo CSV."]) is True
    assert hay_coincidencia_lexica("¿qué es JWT?", ["La API valida el token jwt."]) is True
