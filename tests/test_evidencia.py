"""Tests unitarios de configuración y evaluación de evidencia suficiente (M2-09)."""

from dataclasses import FrozenInstanceError, asdict
import logging
from uuid import UUID, uuid4

from pydantic import ValidationError
import pytest

from app.config import Settings, settings
from app.services.busqueda import ResultadoBusqueda
from app.services.evidencia import (
    DecisionEvidencia,
    EvaluadorDesactivado,
    EvaluadorEvidencia,
    EvaluadorPorUmbral,
    MotivoEvidencia,
    get_evaluador_evidencia,
)

_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_TEST = "test-only-jwt-secret-key-with-at-least-32-bytes"


def _resultado(score: float, *, chunk_id: UUID | None = None) -> ResultadoBusqueda:
    """Construye un ResultadoBusqueda mínimo con el score indicado."""
    return ResultadoBusqueda(
        fragmento="Fragmento de prueba",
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


def _crear_settings(**kwargs: object) -> Settings:
    """Instancia Settings sin leer `.env`, con los valores mínimos obligatorios."""
    return Settings(
        _env_file=None,
        database_url=_DATABASE_URL_TEST,
        jwt_secret=_SECRETO_TEST,
        **kwargs,
    )


# --- EvaluadorPorUmbral ------------------------------------------------------------------


def test_umbral_score_igual_al_umbral_es_suficiente() -> None:
    """Un score exactamente igual al umbral cuenta como evidencia suficiente."""
    evaluador = EvaluadorPorUmbral(umbral=0.865)

    decision = evaluador.evaluar("¿Cómo registro un débito?", [_resultado(0.865)])

    assert decision == DecisionEvidencia(
        suficiente=True,
        mejor_score=0.865,
        umbral=0.865,
        backend="umbral",
        motivo=MotivoEvidencia.SCORE_SUFICIENTE,
    )
    assert decision.motivo == "score_suficiente"


def test_umbral_score_apenas_debajo_no_es_suficiente() -> None:
    """Caso del spike (P034): 0.8630 queda justo por debajo de 0.865."""
    evaluador = EvaluadorPorUmbral(umbral=0.865)

    decision = evaluador.evaluar(
        "en la pestaña mensajes me aparece Sin mensajes, ¿está fallando algo?",
        [_resultado(0.8630)],
    )

    assert decision == DecisionEvidencia(
        suficiente=False,
        mejor_score=0.8630,
        umbral=0.865,
        backend="umbral",
        motivo=MotivoEvidencia.SCORE_BAJO_UMBRAL,
    )
    assert decision.motivo == "score_bajo_umbral"


def test_umbral_score_apenas_arriba_es_suficiente() -> None:
    """Caso del spike (P097): 0.8675 queda justo por encima de 0.865."""
    evaluador = EvaluadorPorUmbral(umbral=0.865)

    decision = evaluador.evaluar(
        "no me deja adjuntar un pdf de 2 MB, se queda cargando para siempre",
        [_resultado(0.8675)],
    )

    assert decision == DecisionEvidencia(
        suficiente=True,
        mejor_score=0.8675,
        umbral=0.865,
        backend="umbral",
        motivo=MotivoEvidencia.SCORE_SUFICIENTE,
    )


def test_umbral_resultados_desordenados_toma_el_maximo() -> None:
    """No asume que los resultados vengan ordenados y evalúa contra el máximo score."""
    evaluador = EvaluadorPorUmbral(umbral=0.865)
    resultados = [
        _resultado(0.7100),
        _resultado(0.8400),
        _resultado(0.9128),
        _resultado(0.8200),
    ]

    decision = evaluador.evaluar("que indicadores muestra el tablero", resultados)

    assert decision.suficiente is True
    assert decision.mejor_score == 0.9128
    assert decision.umbral == 0.865
    assert decision.backend == "umbral"
    assert decision.motivo == "score_suficiente"


def test_umbral_lista_vacia_da_sin_resultados() -> None:
    """Sin fragmentos recuperados, devuelve suficiente=False y mejor_score=None."""
    evaluador = EvaluadorPorUmbral(umbral=0.865)

    decision = evaluador.evaluar("¿Quién ganó el mundial 2022?", [])

    assert decision == DecisionEvidencia(
        suficiente=False,
        mejor_score=None,
        umbral=0.865,
        backend="umbral",
        motivo=MotivoEvidencia.SIN_RESULTADOS,
    )
    assert decision.motivo == "sin_resultados"


def test_decision_evidencia_es_inmutable() -> None:
    """DecisionEvidencia es un dataclass congelado (frozen=True)."""
    decision = EvaluadorPorUmbral(umbral=0.865).evaluar("consulta", [_resultado(0.9)])

    with pytest.raises(FrozenInstanceError):
        decision.suficiente = False  # type: ignore[misc]


@pytest.mark.parametrize("umbral_invalido", [0, 0.0, -0.1, 1.01, 1.5, float("nan"), float("inf"), True])
def test_evaluador_por_umbral_rechaza_umbral_fuera_de_rango(umbral_invalido: object) -> None:
    """El constructor rechaza umbrales fuera de (0, 1], no finitos o booleanos."""
    with pytest.raises(ValueError, match="umbral"):
        EvaluadorPorUmbral(umbral=umbral_invalido)  # type: ignore[arg-type]


# --- EvaluadorDesactivado ----------------------------------------------------------------


def test_desactivado_con_resultados_es_suficiente_sin_umbral_y_calcula_mejor_score() -> None:
    """Con filtro apagado, cualquier lista no vacía alcanza y calcula el máximo score."""
    evaluador = EvaluadorDesactivado()
    resultados = [_resultado(0.12), _resultado(0.45), _resultado(0.31)]

    decision = evaluador.evaluar("consulta de prueba", resultados)

    assert isinstance(evaluador, EvaluadorEvidencia)
    assert decision == DecisionEvidencia(
        suficiente=True,
        mejor_score=0.45,
        umbral=None,
        backend="desactivado",
        motivo=MotivoEvidencia.EVALUACION_DESACTIVADA,
    )
    assert decision.motivo == "evaluacion_desactivada"


def test_desactivado_lista_vacia_no_es_suficiente() -> None:
    """Sin fragmentos no hay evidencia aunque el filtro por umbral esté desactivado."""
    evaluador = EvaluadorDesactivado()

    decision = evaluador.evaluar("consulta sin resultados", [])

    assert decision == DecisionEvidencia(
        suficiente=False,
        mejor_score=None,
        umbral=None,
        backend="desactivado",
        motivo=MotivoEvidencia.SIN_RESULTADOS,
    )


# --- Factory get_evaluador_evidencia -----------------------------------------------------


def test_get_evaluador_evidencia_devuelve_umbral_y_respeta_cambios_en_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Devuelve EvaluadorPorUmbral y refleja cambios de umbral sin quedar cacheado."""
    monkeypatch.setattr(settings, "evidencia_backend", "umbral")
    monkeypatch.setattr(settings, "umbral_evidencia", 0.865)

    evaluador_1 = get_evaluador_evidencia()
    assert isinstance(evaluador_1, EvaluadorPorUmbral)
    assert evaluador_1.umbral == 0.865

    monkeypatch.setattr(settings, "umbral_evidencia", 0.90)

    evaluador_2 = get_evaluador_evidencia()
    assert isinstance(evaluador_2, EvaluadorPorUmbral)
    assert evaluador_2.umbral == 0.90
    assert evaluador_2.evaluar("pregunta", [_resultado(0.88)]).suficiente is False


def test_get_evaluador_evidencia_devuelve_desactivado(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Devuelve EvaluadorDesactivado cuando settings.evidencia_backend es 'desactivado'."""
    monkeypatch.setattr(settings, "evidencia_backend", "desactivado")

    evaluador = get_evaluador_evidencia()

    assert isinstance(evaluador, EvaluadorDesactivado)


def test_get_evaluador_evidencia_backend_no_soportado_falla(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Falla con ValueError claro si settings.evidencia_backend tiene un valor no soportado."""
    monkeypatch.setattr(settings, "evidencia_backend", "laya")

    with pytest.raises(ValueError) as exc_info:
        get_evaluador_evidencia()

    mensaje = str(exc_info.value)
    assert "umbral" in mensaje
    assert "desactivado" in mensaje


# --- Configuración (Settings) ------------------------------------------------------------


def test_config_evidencia_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin variables de entorno usa backend='umbral' y umbral_evidencia=0.865."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_TEST)
    monkeypatch.delenv("EVIDENCIA_BACKEND", raising=False)
    monkeypatch.delenv("UMBRAL_EVIDENCIA", raising=False)

    cfg = Settings(_env_file=None)

    assert cfg.evidencia_backend == "umbral"
    assert cfg.umbral_evidencia == 0.865


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        (" UMBRAL ", "umbral"),
        ("Umbral", "umbral"),
        ("\tDESACTIVADO\n", "desactivado"),
    ],
)
def test_config_evidencia_backend_normaliza_espacios_y_mayusculas(
    entrada: str,
    esperado: str,
) -> None:
    """Normaliza EVIDENCIA_BACKEND con strip().lower()."""
    cfg = _crear_settings(evidencia_backend=entrada)

    assert cfg.evidencia_backend == esperado


@pytest.mark.parametrize("backend_invalido", ["laya", "", "   ", "hibrido"])
def test_config_evidencia_backend_invalido_falla_listando_permitidos(
    backend_invalido: str,
) -> None:
    """Cualquier backend fuera de los permitidos (incluido 'laya') frena el arranque."""
    with pytest.raises(ValidationError) as exc_info:
        _crear_settings(evidencia_backend=backend_invalido)

    mensaje = str(exc_info.value)
    assert "umbral" in mensaje
    assert "desactivado" in mensaje


@pytest.mark.parametrize("umbral_invalido", [0, -0.2, 1.5])
def test_config_umbral_evidencia_fuera_de_rango_falla(umbral_invalido: float) -> None:
    """Rechaza UMBRAL_EVIDENCIA <= 0 o > 1."""
    with pytest.raises(ValidationError, match="umbral_evidencia"):
        _crear_settings(umbral_evidencia=umbral_invalido)


def test_config_umbral_evidencia_uno_es_valido() -> None:
    """Acepta UMBRAL_EVIDENCIA=1 (cota superior inclusiva le=1)."""
    cfg = _crear_settings(umbral_evidencia=1)

    assert cfg.umbral_evidencia == 1.0


# --- Privacidad: nunca exponer ni loguear la pregunta ------------------------------------


@pytest.mark.parametrize(
    "evaluador",
    [EvaluadorPorUmbral(umbral=0.865), EvaluadorDesactivado()],
)
def test_decision_y_logs_no_contienen_el_texto_de_la_pregunta(
    evaluador: EvaluadorEvidencia,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """La decisión devuelta y los logs nunca exponen el texto de la pregunta."""
    pregunta_sensible = "consulta-privada-dni-99887766-no-loguear"

    with caplog.at_level(logging.DEBUG):
        decision_con = evaluador.evaluar(pregunta_sensible, [_resultado(0.90)])
        decision_sin = evaluador.evaluar(pregunta_sensible, [])

    for decision in (decision_con, decision_sin):
        assert pregunta_sensible not in str(decision)
        assert pregunta_sensible not in repr(decision)
        assert pregunta_sensible not in str(asdict(decision))
    assert pregunta_sensible not in caplog.text
