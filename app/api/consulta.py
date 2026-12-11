"""Endpoint de consulta vectorial con evaluación de evidencia (`POST /api/query`, M2-06 / M2-10)."""

import logging
import time

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.cliente_actual import cliente_id_actual
from app.config import settings
from app.database import get_db
from app.errors import ApiError, ErrorCode
from app.schemas import ConsultaRequest, ConsultaResponse, ResultadoConsulta
from app.services.busqueda import buscar_fragmentos
from app.services.evidencia import MotivoEvidencia, get_evaluador_evidencia

logger = logging.getLogger(__name__)

_MAX_LOG_FIELD_LEN = 120

MENSAJE_EVIDENCIA_SUFICIENTE = "Se encontró evidencia suficiente en la documentación."
MENSAJE_EVIDENCIA_INSUFICIENTE = (
    "No se encontró evidencia suficiente en la documentación para responder la pregunta."
)
MENSAJE_SIN_DOCUMENTOS = "No hay documentos indexados para responder la pregunta."

_MENSAJES_POR_MOTIVO: dict[MotivoEvidencia, str] = {
    MotivoEvidencia.SCORE_SUFICIENTE: MENSAJE_EVIDENCIA_SUFICIENTE,
    MotivoEvidencia.EVALUACION_DESACTIVADA: MENSAJE_EVIDENCIA_SUFICIENTE,
    MotivoEvidencia.SCORE_BAJO_UMBRAL: MENSAJE_EVIDENCIA_INSUFICIENTE,
    MotivoEvidencia.SIN_RESULTADOS: MENSAJE_SIN_DOCUMENTOS,
}

router = APIRouter(prefix="/api", tags=["query"])


def _sanitizar_valor_log(valor: str | None) -> str:
    """Devuelve un valor seguro en una sola línea para incluir en logs."""
    if valor is None:
        return "-"
    limpio = " ".join("".join(ch if ch.isprintable() else " " for ch in valor).split())
    if not limpio:
        return "-"
    if len(limpio) > _MAX_LOG_FIELD_LEN:
        limpio = f"{limpio[:_MAX_LOG_FIELD_LEN]}..."
    if " " in limpio:
        return f'"{limpio.replace(chr(34), chr(39))}"'
    return limpio


def _log_consulta(
    *,
    cliente_id: str,
    largo_pregunta: int,
    k: int,
    resultados: int,
    mejor_score: float | None,
    evidencia_suficiente: bool | None,
    motivo: str | None,
    codigo: int,
    duracion_ms: float,
) -> None:
    """Emite una línea de log por consulta respondida sin incluir el texto de la pregunta."""
    nivel = logging.WARNING if codigo >= 400 else logging.INFO
    score_texto = "-" if mejor_score is None else f"{mejor_score:.4f}"
    evidencia_texto = (
        "-"
        if evidencia_suficiente is None
        else ("true" if evidencia_suficiente else "false")
    )
    motivo_texto = "-" if motivo is None else motivo
    logger.log(
        nivel,
        "Consulta POST /api/query clienteId=%s largo_pregunta=%d k=%d resultados=%d "
        "mejor_score=%s evidencia_suficiente=%s motivo=%s codigo=%d duracion_ms=%.2f",
        cliente_id,
        largo_pregunta,
        k,
        resultados,
        score_texto,
        evidencia_texto,
        motivo_texto,
        codigo,
        duracion_ms,
    )


@router.post("/query", response_model=ConsultaResponse)
def consultar(
    cuerpo: ConsultaRequest,
    cliente_id: str = Depends(cliente_id_actual),
    db: Session = Depends(get_db),
) -> ConsultaResponse:
    """Busca los k fragmentos más similares, evalúa si la evidencia alcanza y devuelve las fuentes."""
    inicio = time.perf_counter()
    cliente_log = _sanitizar_valor_log(cliente_id)
    pregunta = cuerpo.question
    largo_pregunta = len(pregunta)

    if largo_pregunta > settings.max_query_chars:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_consulta(
            cliente_id=cliente_log,
            largo_pregunta=largo_pregunta,
            k=cuerpo.k,
            resultados=0,
            mejor_score=None,
            evidencia_suficiente=None,
            motivo=None,
            codigo=status.HTTP_400_BAD_REQUEST,
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_400_BAD_REQUEST,
            ErrorCode.QUERY_TOO_LONG,
            f"La pregunta supera el máximo de {settings.max_query_chars} caracteres.",
        )

    fragmentos = buscar_fragmentos(db, cliente_id, pregunta, cuerpo.k)
    decision = get_evaluador_evidencia().evaluar(pregunta, fragmentos)
    mejor_score = (
        round(decision.mejor_score, 4) if decision.mejor_score is not None else None
    )
    mensaje = _MENSAJES_POR_MOTIVO[decision.motivo]

    resultados = [
        ResultadoConsulta(
            content=item.fragmento,
            score=round(item.score, 4),
            documentId=item.document_id,
            filename=item.filename,
            source=item.source,
            repo=item.repo,
            path=item.path,
            page=item.pagina,
            chunkIndex=item.chunk_index,
        )
        for item in fragmentos
    ]

    duracion_ms = (time.perf_counter() - inicio) * 1000
    _log_consulta(
        cliente_id=cliente_log,
        largo_pregunta=largo_pregunta,
        k=cuerpo.k,
        resultados=len(resultados),
        mejor_score=mejor_score,
        evidencia_suficiente=decision.suficiente,
        motivo=decision.motivo.value,
        codigo=status.HTTP_200_OK,
        duracion_ms=duracion_ms,
    )

    return ConsultaResponse(
        question=pregunta,
        k=cuerpo.k,
        sufficientEvidence=decision.suficiente,
        bestScore=mejor_score,
        threshold=decision.umbral,
        reason=decision.motivo.value,
        message=mensaje,
        resultsCount=len(resultados),
        results=resultados,
    )
