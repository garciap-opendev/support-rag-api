"""Tests unitarios del filtro de preguntas sin sentido y chequeo léxico."""

from dataclasses import asdict
import json
import logging
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app.config import Settings, settings
from app.services.busqueda import ResultadoBusqueda
from app.services.evidencia import (
    DecisionEvidencia,
    EvaluadorConFiltros,
    EvaluadorDesactivado,
    EvaluadorPorUmbral,
    MotivoEvidencia,
    get_evaluador_evidencia,
)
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


# --- Wrapper EvaluadorConFiltros ---------------------------------------------------------


_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_TEST = "test-only-jwt-secret-key-with-at-least-32-bytes"


def _resultado(
    score: float,
    fragmento: str,
    *,
    chunk_id: UUID | None = None,
) -> ResultadoBusqueda:
    return ResultadoBusqueda(
        fragmento=fragmento,
        score=score,
        document_id=uuid4(),
        filename="manual.pdf",
        source="upload",
        repo=None,
        path=None,
        pagina=1,
        chunk_index=0,
        chunk_id=chunk_id or uuid4(),
    )


def test_wrapper_decision_insuficiente_queda_igual() -> None:
    """Nunca modifica una decisión que ya era insuficiente (bajo umbral o sin resultados)."""
    evaluador = EvaluadorConFiltros(EvaluadorPorUmbral(umbral=0.865))

    bajo = evaluador.evaluar(
        "asca dwefgh6h .pñ.p",
        [_resultado(0.81, "Manual de usuario · versión 3.0")],
    )
    assert bajo == DecisionEvidencia(
        suficiente=False,
        mejor_score=0.81,
        umbral=0.865,
        backend="umbral",
        motivo=MotivoEvidencia.SCORE_BAJO_UMBRAL,
    )

    vacio = evaluador.evaluar("asdfghjkl", [])
    assert vacio == DecisionEvidencia(
        suficiente=False,
        mejor_score=None,
        umbral=0.865,
        backend="umbral",
        motivo=MotivoEvidencia.SIN_RESULTADOS,
    )


def test_wrapper_suficiente_mas_sin_sentido_conserva_metadatos() -> None:
    """Suficiente + pregunta basura -> pregunta_sin_sentido conservando score, umbral y backend."""
    evaluador = EvaluadorConFiltros(EvaluadorPorUmbral(umbral=0.865))
    pregunta = "asca dwefgh6h .pñ.p 123'12l'0xlasxp´ñ{ .{.{ñ,{ñ,ñ"

    decision = evaluador.evaluar(
        pregunta,
        [_resultado(0.8687, "Manual de usuario · versión 3.0 · 17/11/2026 10 / 17")],
    )

    assert decision == DecisionEvidencia(
        suficiente=False,
        mejor_score=0.8687,
        umbral=0.865,
        backend="umbral",
        motivo=MotivoEvidencia.PREGUNTA_SIN_SENTIDO,
    )


def test_wrapper_suficiente_mas_sin_coincidencia_lexica() -> None:
    """Pregunta válida sin términos en común con los fragmentos -> sin_coincidencia_lexica."""
    evaluador = EvaluadorConFiltros(EvaluadorPorUmbral(umbral=0.865))

    decision = evaluador.evaluar(
        "mesa bicicleta lámpara empanada",
        [_resultado(0.89, "Manual de usuario · versión 3.0 · 17/11/2026 10 / 17")],
    )

    assert decision == DecisionEvidencia(
        suficiente=False,
        mejor_score=0.89,
        umbral=0.865,
        backend="umbral",
        motivo=MotivoEvidencia.SIN_COINCIDENCIA_LEXICA,
    )


def test_wrapper_chequeo_lexico_respeta_score_minimo_candidatos() -> None:
    """Con score_minimo_lexico=0.84, un fragmento entre 0.84 y 0.865 cuenta; uno < 0.84 no."""
    evaluador = EvaluadorConFiltros(
        EvaluadorPorUmbral(umbral=0.865),
        score_minimo_lexico=0.84,
    )

    resultados_entre_minimo_y_umbral = [
        _resultado(0.88, "Manual de usuario · versión 3.0 · 17/11/2026 10 / 17"),
        _resultado(0.85, "Para cargar un débito abrí Alertas."),
    ]
    decision_ok = evaluador.evaluar("¿Cómo cargo un débito?", resultados_entre_minimo_y_umbral)
    assert decision_ok.suficiente is True
    assert decision_ok.motivo == MotivoEvidencia.SCORE_SUFICIENTE

    resultados_bajo_minimo = [
        _resultado(0.88, "Manual de usuario · versión 3.0 · 17/11/2026 10 / 17"),
        _resultado(0.83, "Para cargar un débito abrí Alertas."),
    ]
    decision_rechazada = evaluador.evaluar("¿Cómo cargo un débito?", resultados_bajo_minimo)
    assert decision_rechazada.suficiente is False
    assert decision_rechazada.motivo == MotivoEvidencia.SIN_COINCIDENCIA_LEXICA
    assert decision_rechazada.mejor_score == 0.88
    assert decision_rechazada.umbral == 0.865


def test_wrapper_chequeo_lexico_con_score_minimo_cero_mira_todos_los_resultados() -> None:
    """Con score_minimo_lexico=0, el chequeo léxico revisa todos los fragmentos recuperados."""
    evaluador = EvaluadorConFiltros(
        EvaluadorPorUmbral(umbral=0.865),
        score_minimo_lexico=0.0,
    )
    resultados = [
        _resultado(0.88, "Manual de usuario · versión 3.0 · 17/11/2026 10 / 17"),
        _resultado(0.50, "Para cargar un débito abrí Alertas."),
    ]

    decision = evaluador.evaluar("¿Cómo cargo un débito?", resultados)

    assert decision.suficiente is True
    assert decision.motivo == MotivoEvidencia.SCORE_SUFICIENTE


def test_wrapper_con_flags_apagados_no_cambia_decision() -> None:
    """Con ambos flags apagados, el wrapper devuelve la decisión base sin alterarla."""
    evaluador = EvaluadorConFiltros(
        EvaluadorPorUmbral(umbral=0.865),
        filtro_sin_sentido=False,
        filtro_lexico=False,
    )

    decision = evaluador.evaluar(
        "asdfghjkl",
        [_resultado(0.90, "Fragmento cualquiera.")],
    )

    assert decision.suficiente is True
    assert decision.motivo == MotivoEvidencia.SCORE_SUFICIENTE


def test_wrapper_no_loguea_ni_expone_pregunta_ni_contenido(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """EvaluadorConFiltros nunca loguea ni expone la pregunta ni los fragmentos."""
    evaluador = EvaluadorConFiltros(EvaluadorPorUmbral(umbral=0.865))
    pregunta_privada = "secreto-afiliado-998877"
    contenido_privado = "contenido-confidencial-manual-112233"

    with caplog.at_level(logging.DEBUG):
        decision = evaluador.evaluar(pregunta_privada, [_resultado(0.90, contenido_privado)])

    for texto in (pregunta_privada, contenido_privado):
        assert texto not in str(decision)
        assert texto not in repr(decision)
        assert texto not in str(asdict(decision))
        assert texto not in caplog.text


def test_get_evaluador_evidencia_envuelve_solo_en_backend_umbral_con_flags_activos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Backend umbral envuelve cuando hay algún flag activo; desactivado nunca envuelve."""
    monkeypatch.setattr(settings, "evidencia_backend", "umbral")
    monkeypatch.setattr(settings, "umbral_evidencia", 0.865)
    monkeypatch.setattr(settings, "evidencia_score_minimo", 0.84)
    monkeypatch.setattr(settings, "filtro_sin_sentido", True)
    monkeypatch.setattr(settings, "filtro_lexico", True)

    evaluador_umbral = get_evaluador_evidencia()
    assert isinstance(evaluador_umbral, EvaluadorConFiltros)
    assert isinstance(evaluador_umbral.base, EvaluadorPorUmbral)
    assert evaluador_umbral.umbral == 0.865
    assert evaluador_umbral.score_minimo_lexico == 0.84

    monkeypatch.setattr(settings, "evidencia_backend", "desactivado")
    evaluador_desactivado = get_evaluador_evidencia()
    assert isinstance(evaluador_desactivado, EvaluadorDesactivado)


# --- Configuración (FILTRO_SIN_SENTIDO / FILTRO_LEXICO) ----------------------------------


def test_config_filtros_defaults_y_lectura_false_desde_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FILTRO_SIN_SENTIDO y FILTRO_LEXICO valen True por defecto y leen false del entorno."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_TEST)
    monkeypatch.delenv("FILTRO_SIN_SENTIDO", raising=False)
    monkeypatch.delenv("FILTRO_LEXICO", raising=False)

    cfg_default = Settings(_env_file=None)
    assert cfg_default.filtro_sin_sentido is True
    assert cfg_default.filtro_lexico is True

    monkeypatch.setenv("FILTRO_SIN_SENTIDO", "false")
    monkeypatch.setenv("FILTRO_LEXICO", "false")

    cfg_apagados = Settings(_env_file=None)
    assert cfg_apagados.filtro_sin_sentido is False
    assert cfg_apagados.filtro_lexico is False
