"""Endpoint de consulta vectorial con evaluación de evidencia y filtro por repos (`POST /api/query`, M2-06 / M2-10 / M2-19)."""

from dataclasses import dataclass
import logging
import time

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.cliente_actual import cliente_id_actual
from app.config import settings
from app.database import get_db
from app.errors import ApiError, ErrorCode
from app.schemas import ConsultaRequest, ConsultaResponse, ResultadoConsulta
from app.services.busqueda import ResultadoBusqueda, buscar_fragmentos
from app.services.evidencia import (
    DecisionEvidencia,
    MotivoEvidencia,
    get_evaluador_evidencia,
)
from app.services.repositorios import RepoDesconocidoError, obtener_repo_del_cliente
from app.services.seleccion_evidencia import seleccionar_evidencia_con_config

logger = logging.getLogger(__name__)

_MAX_LOG_FIELD_LEN = 120

MENSAJE_EVIDENCIA_SUFICIENTE = "Se encontró evidencia suficiente en la documentación."
MENSAJE_EVIDENCIA_INSUFICIENTE = (
    "No se encontró evidencia suficiente en la documentación para responder la pregunta."
)
MENSAJE_SIN_DOCUMENTOS = "No hay documentos indexados para responder la pregunta."
MENSAJE_PREGUNTA_SIN_SENTIDO = (
    "La pregunta no tiene texto reconocible para buscar en la documentación."
)
MENSAJE_REPO_DESCONOCIDO = (
    "Alguno de los repositorios indicados no está configurado o está inactivo para este cliente."
)

_MENSAJES_POR_MOTIVO: dict[MotivoEvidencia, str] = {
    MotivoEvidencia.SCORE_SUFICIENTE: MENSAJE_EVIDENCIA_SUFICIENTE,
    MotivoEvidencia.EVALUACION_DESACTIVADA: MENSAJE_EVIDENCIA_SUFICIENTE,
    MotivoEvidencia.SCORE_BAJO_UMBRAL: MENSAJE_EVIDENCIA_INSUFICIENTE,
    MotivoEvidencia.SIN_RESULTADOS: MENSAJE_SIN_DOCUMENTOS,
    MotivoEvidencia.PREGUNTA_SIN_SENTIDO: MENSAJE_PREGUNTA_SIN_SENTIDO,
    MotivoEvidencia.SIN_COINCIDENCIA_LEXICA: MENSAJE_EVIDENCIA_INSUFICIENTE,
}

router = APIRouter(prefix="/api", tags=["query"])


@dataclass(frozen=True)
class BusquedaConEvidencia:
    """Resultado de buscar fragmentos, evaluar si alcanza la evidencia y filtrarla."""

    fragmentos: list[ResultadoBusqueda]
    decision: DecisionEvidencia
    evidencia: list[ResultadoBusqueda]
    desc_duplicado: int
    desc_score: int
    desc_tope: int


def buscar_y_seleccionar_evidencia(
    db: Session,
    cliente_id: str,
    pregunta: str,
    k: int = 20,
    repos: list[str] | None = None,
) -> BusquedaConEvidencia:
    """Busca fragmentos vectoriales, evalúa evidencia suficiente y aplica la selección."""
    fragmentos = buscar_fragmentos(db, cliente_id, pregunta, k, repos=repos)
    decision = get_evaluador_evidencia().evaluar(pregunta, fragmentos)
    if decision.suficiente:
        seleccion = seleccionar_evidencia_con_config(fragmentos)
        return BusquedaConEvidencia(
            fragmentos=fragmentos,
            decision=decision,
            evidencia=seleccion.evidencia,
            desc_duplicado=seleccion.descartados_duplicado,
            desc_score=seleccion.descartados_score,
            desc_tope=seleccion.descartados_tope,
        )
    return BusquedaConEvidencia(
        fragmentos=fragmentos,
        decision=decision,
        evidencia=[],
        desc_duplicado=0,
        desc_score=0,
        desc_tope=0,
    )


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


def _a_resultado_consulta(item: ResultadoBusqueda) -> ResultadoConsulta:
    """Convierte un `ResultadoBusqueda` en el esquema de salida con score redondeado."""
    return ResultadoConsulta(
        content=item.fragmento,
        score=round(item.score, 4),
        documentId=item.document_id,
        filename=item.filename,
        source=item.source,
        repo=item.repo,
        path=item.path,
        page=item.pagina,
        chunkIndex=item.chunk_index,
        chunkId=item.chunk_id,
    )


def _log_consulta(
    *,
    cliente_id: str,
    largo_pregunta: int,
    k: int,
    repos_count: int | None,
    resultados: int,
    evidencia: int | None,
    desc_duplicado: int | None,
    desc_score: int | None,
    desc_tope: int | None,
    mejor_score: float | None,
    evidencia_suficiente: bool | None,
    motivo: str | None,
    codigo: int,
    duracion_ms: float,
) -> None:
    """Emite una línea de log por consulta respondida sin incluir la pregunta, contenido ni repos."""
    nivel = logging.WARNING if codigo >= 400 else logging.INFO
    repos_texto = "-" if repos_count is None else str(repos_count)
    evidencia_cant_texto = "-" if evidencia is None else str(evidencia)
    desc_duplicado_texto = "-" if desc_duplicado is None else str(desc_duplicado)
    desc_score_texto = "-" if desc_score is None else str(desc_score)
    desc_tope_texto = "-" if desc_tope is None else str(desc_tope)
    score_texto = "-" if mejor_score is None else f"{mejor_score:.4f}"
    evidencia_texto = (
        "-"
        if evidencia_suficiente is None
        else ("true" if evidencia_suficiente else "false")
    )
    motivo_texto = "-" if motivo is None else motivo
    logger.log(
        nivel,
        "Consulta POST /api/query clienteId=%s largo_pregunta=%d k=%d repos=%s resultados=%d "
        "evidencia=%s desc_duplicado=%s desc_score=%s desc_tope=%s "
        "mejor_score=%s evidencia_suficiente=%s motivo=%s codigo=%d duracion_ms=%.2f",
        cliente_id,
        largo_pregunta,
        k,
        repos_texto,
        resultados,
        evidencia_cant_texto,
        desc_duplicado_texto,
        desc_score_texto,
        desc_tope_texto,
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
    repos_count = None if cuerpo.repos is None else len(cuerpo.repos)

    if largo_pregunta > settings.max_query_chars:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_consulta(
            cliente_id=cliente_log,
            largo_pregunta=largo_pregunta,
            k=cuerpo.k,
            repos_count=repos_count,
            resultados=0,
            evidencia=None,
            desc_duplicado=None,
            desc_score=None,
            desc_tope=None,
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

    repos_resueltos: list[str] | None = None
    if cuerpo.repos is not None:
        try:
            repos_resueltos = [
                obtener_repo_del_cliente(cliente_id, repo).repo
                for repo in cuerpo.repos
            ]
        except RepoDesconocidoError as exc:
            duracion_ms = (time.perf_counter() - inicio) * 1000
            _log_consulta(
                cliente_id=cliente_log,
                largo_pregunta=largo_pregunta,
                k=cuerpo.k,
                repos_count=repos_count,
                resultados=0,
                evidencia=None,
                desc_duplicado=None,
                desc_score=None,
                desc_tope=None,
                mejor_score=None,
                evidencia_suficiente=None,
                motivo=None,
                codigo=status.HTTP_400_BAD_REQUEST,
                duracion_ms=duracion_ms,
            )
            raise ApiError(
                status.HTTP_400_BAD_REQUEST,
                ErrorCode.UNKNOWN_REPO,
                MENSAJE_REPO_DESCONOCIDO,
            ) from exc

    busqueda = buscar_y_seleccionar_evidencia(
        db, cliente_id, pregunta, cuerpo.k, repos=repos_resueltos
    )
    fragmentos = busqueda.fragmentos
    decision = busqueda.decision
    mejor_score = (
        round(decision.mejor_score, 4) if decision.mejor_score is not None else None
    )
    mensaje = _MENSAJES_POR_MOTIVO[decision.motivo]

    resultados = [_a_resultado_consulta(item) for item in fragmentos]
    evidencia = [_a_resultado_consulta(item) for item in busqueda.evidencia]
    desc_duplicado = busqueda.desc_duplicado
    desc_score = busqueda.desc_score
    desc_tope = busqueda.desc_tope

    duracion_ms = (time.perf_counter() - inicio) * 1000
    _log_consulta(
        cliente_id=cliente_log,
        largo_pregunta=largo_pregunta,
        k=cuerpo.k,
        repos_count=repos_count,
        resultados=len(resultados),
        evidencia=len(evidencia),
        desc_duplicado=desc_duplicado,
        desc_score=desc_score,
        desc_tope=desc_tope,
        mejor_score=mejor_score,
        evidencia_suficiente=decision.suficiente,
        motivo=decision.motivo.value,
        codigo=status.HTTP_200_OK,
        duracion_ms=duracion_ms,
    )

    return ConsultaResponse(
        question=pregunta,
        k=cuerpo.k,
        repos=repos_resueltos,
        sufficientEvidence=decision.suficiente,
        bestScore=mejor_score,
        threshold=decision.umbral,
        reason=decision.motivo.value,
        message=mensaje,
        resultsCount=len(resultados),
        results=resultados,
        evidenceCount=len(evidencia),
        evidence=evidencia,
        evidenceIds=[item.chunkId for item in evidencia],
    )
