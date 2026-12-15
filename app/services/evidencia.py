"""Evaluador de evidencia suficiente sobre resultados de búsqueda vectorial (M2-09).

No depende de HTTP ni de la base de datos: recibe la pregunta y los fragmentos
recuperados por `buscar_fragmentos` y devuelve una `DecisionEvidencia`.

Regla del baseline por umbral:
- Si no hay resultados → falta evidencia (`sin_resultados`).
- Si el mejor `score` (`max(r.score for r in resultados)`, sin asumir orden) es
  mayor o igual a `UMBRAL_EVIDENCIA` → la evidencia alcanza (`score_suficiente`).
- Si el mejor `score` es menor que `UMBRAL_EVIDENCIA` → falta evidencia
  (`score_bajo_umbral`).

El valor por defecto `0.865` surge del spike comparativo de Laya frente al baseline
por umbral sobre el set de 116 preguntas de Omint con `intfloat/multilingual-e5-small`
y chunking `500/100` (ver `docs/evaluacion/spike-laya.md` y `eval/baseline_umbral.py`). Si
cambian el modelo de embeddings o el chunking, conviene volver a medir el umbral.

El diseño con la interfaz abstracta `EvaluadorEvidencia` deja preparada la extensión
a otros backends (por ejemplo Laya en el futuro) sin acoplarlos al flujo actual.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
import math

from app.config import ALLOWED_EVIDENCIA_BACKENDS, settings
from app.services.busqueda import ResultadoBusqueda


class MotivoEvidencia(StrEnum):
    """Motivo de la decisión sobre si la evidencia recuperada alcanza."""

    SCORE_SUFICIENTE = "score_suficiente"
    SCORE_BAJO_UMBRAL = "score_bajo_umbral"
    SIN_RESULTADOS = "sin_resultados"
    EVALUACION_DESACTIVADA = "evaluacion_desactivada"


@dataclass(frozen=True)
class DecisionEvidencia:
    """Resultado inmutable de evaluar si los fragmentos recuperados alcanzan."""

    suficiente: bool
    mejor_score: float | None
    umbral: float | None
    backend: str
    motivo: MotivoEvidencia


class EvaluadorEvidencia(ABC):
    """Interfaz abstracta para evaluadores de evidencia suficiente."""

    @abstractmethod
    def evaluar(
        self,
        pregunta: str,
        resultados: Sequence[ResultadoBusqueda],
    ) -> DecisionEvidencia:
        """Decide si los resultados recuperados alcanzan para responder la pregunta.

        `pregunta` forma parte de la firma para futuros backends semánticos (como Laya);
        las implementaciones no deben loguear nunca el texto de la pregunta ni incluirlo
        en la decisión.
        """


class EvaluadorPorUmbral(EvaluadorEvidencia):
    """Evalúa evidencia comparando el mejor score vectorial contra un umbral fijo.

    Regla: `max(r.score for r in resultados) >= umbral` implica evidencia suficiente
    (el caso de igualdad cuenta como suficiente). El umbral por defecto `0.865`
    proviene del baseline evaluado en `docs/evaluacion/spike-laya.md` (M2-11).
    """

    def __init__(self, umbral: float) -> None:
        if (
            isinstance(umbral, bool)
            or not isinstance(umbral, (int, float))
            or not math.isfinite(umbral)
            or umbral <= 0.0
            or umbral > 1.0
        ):
            raise ValueError(
                "El umbral de evidencia debe ser un número finito en el rango (0, 1]."
            )
        self.umbral = float(umbral)

    def evaluar(
        self,
        pregunta: str,
        resultados: Sequence[ResultadoBusqueda],
    ) -> DecisionEvidencia:
        """Evalúa los resultados tomando el máximo `score` sin asumir que vengan ordenados."""
        del pregunta
        if not resultados:
            return DecisionEvidencia(
                suficiente=False,
                mejor_score=None,
                umbral=self.umbral,
                backend="umbral",
                motivo=MotivoEvidencia.SIN_RESULTADOS,
            )

        mejor_score = max(r.score for r in resultados)
        if mejor_score >= self.umbral:
            return DecisionEvidencia(
                suficiente=True,
                mejor_score=mejor_score,
                umbral=self.umbral,
                backend="umbral",
                motivo=MotivoEvidencia.SCORE_SUFICIENTE,
            )

        return DecisionEvidencia(
            suficiente=False,
            mejor_score=mejor_score,
            umbral=self.umbral,
            backend="umbral",
            motivo=MotivoEvidencia.SCORE_BAJO_UMBRAL,
        )


class EvaluadorDesactivado(EvaluadorEvidencia):
    """Evaluador sin filtro por score, pensado para tests y comparaciones.

    Con al menos un resultado devuelve `suficiente=True` y `umbral=None` (calculando
    igualmente `mejor_score`). Sin resultados devuelve `suficiente=False` con
    `sin_resultados`, porque sin fragmentos no hay evidencia aunque el filtro esté apagado.
    """

    def evaluar(
        self,
        pregunta: str,
        resultados: Sequence[ResultadoBusqueda],
    ) -> DecisionEvidencia:
        """Acepta cualquier lista no vacía de resultados sin aplicar umbral."""
        del pregunta
        if not resultados:
            return DecisionEvidencia(
                suficiente=False,
                mejor_score=None,
                umbral=None,
                backend="desactivado",
                motivo=MotivoEvidencia.SIN_RESULTADOS,
            )

        mejor_score = max(r.score for r in resultados)
        return DecisionEvidencia(
            suficiente=True,
            mejor_score=mejor_score,
            umbral=None,
            backend="desactivado",
            motivo=MotivoEvidencia.EVALUACION_DESACTIVADA,
        )


def get_evaluador_evidencia() -> EvaluadorEvidencia:
    """Devuelve el evaluador de evidencia según la configuración activa (`settings`).

    No usa caché (`lru_cache`) para reflejar cambios en `settings` durante tests.
    """
    backend = settings.evidencia_backend.strip().lower()
    if backend == "umbral":
        return EvaluadorPorUmbral(umbral=settings.umbral_evidencia)
    if backend == "desactivado":
        return EvaluadorDesactivado()

    allowed = ", ".join(sorted(ALLOWED_EVIDENCIA_BACKENDS))
    raise ValueError(
        f"Backend de evaluación de evidencia no soportado '{settings.evidencia_backend}': "
        f"valores permitidos: {allowed}."
    )
