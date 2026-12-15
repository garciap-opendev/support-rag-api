"""Selección y filtrado de evidencia para el MVP3 (MS1).

No depende de HTTP ni de la base de datos: recibe los fragmentos recuperados por
`buscar_fragmentos` y devuelve la evidencia filtrada junto con los contadores de
descarte por etapa.

Orden del filtro (sobre los fragmentos ordenados de forma estable por `score`
descendente):
1. Duplicados por texto normalizado (minúsculas, espacios/saltos de línea
   colapsados en un solo espacio y `strip()`), conservando el de mayor score sin
   importar documento o repositorio.
2. Score mínimo (`score >= score_minimo`; con `0` no se filtra por score).
3. Tope de cantidad (`max_fragmentos`).
4. Tope de caracteres (`max_caracteres`, solo si es `> 0`): el primer fragmento
   entra siempre aunque supere el límite; los siguientes entran solo si no pasan
   el máximo, salteando los que no entran para probar con los siguientes.
"""

from collections.abc import Sequence
from dataclasses import dataclass
import math

from app.config import settings
from app.services.busqueda import ResultadoBusqueda


@dataclass(frozen=True)
class SeleccionEvidencia:
    """Resultado inmutable de la selección de evidencia sobre fragmentos candidatos."""

    evidencia: list[ResultadoBusqueda]
    descartados_duplicado: int
    descartados_score: int
    descartados_tope: int


def normalizar_texto_fragmento(texto: str) -> str:
    """Normaliza un fragmento para detectar duplicados: minúsculas y espacios colapsados."""
    return " ".join(texto.lower().split())


def seleccionar_evidencia(
    fragmentos: Sequence[ResultadoBusqueda],
    *,
    score_minimo: float,
    max_fragmentos: int,
    max_caracteres: int,
) -> SeleccionEvidencia:
    """Filtra fragmentos candidatos y devuelve la evidencia ordenada con sus descartes."""
    if (
        isinstance(score_minimo, bool)
        or not isinstance(score_minimo, (int, float))
        or not math.isfinite(score_minimo)
        or score_minimo < 0.0
        or score_minimo > 1.0
    ):
        raise ValueError(
            "score_minimo debe ser un número finito en el rango [0, 1]."
        )
    if isinstance(max_fragmentos, bool) or not isinstance(max_fragmentos, int) or max_fragmentos < 1:
        raise ValueError("max_fragmentos debe ser un entero mayor o igual a 1.")
    if isinstance(max_caracteres, bool) or not isinstance(max_caracteres, int) or max_caracteres < 0:
        raise ValueError("max_caracteres debe ser un entero mayor o igual a 0.")

    if not fragmentos:
        return SeleccionEvidencia(
            evidencia=[],
            descartados_duplicado=0,
            descartados_score=0,
            descartados_tope=0,
        )

    # Timsort es estable: ante empates de score conserva el orden original de entrada.
    ordenados = sorted(fragmentos, key=lambda item: item.score, reverse=True)

    # 1. Duplicados por texto normalizado (sin importar documento o repo).
    sin_duplicados: list[ResultadoBusqueda] = []
    vistos: set[str] = set()
    descartados_duplicado = 0
    for item in ordenados:
        clave = normalizar_texto_fragmento(item.fragmento)
        if clave in vistos:
            descartados_duplicado += 1
            continue
        vistos.add(clave)
        sin_duplicados.append(item)

    # 2. Score mínimo (0 = sin filtro por score).
    if score_minimo > 0:
        por_score: list[ResultadoBusqueda] = []
        descartados_score = 0
        for item in sin_duplicados:
            if item.score < score_minimo:
                descartados_score += 1
            else:
                por_score.append(item)
    else:
        por_score = sin_duplicados
        descartados_score = 0

    # 3. Tope de cantidad.
    if len(por_score) > max_fragmentos:
        por_cantidad = por_score[:max_fragmentos]
        descartados_tope = len(por_score) - max_fragmentos
    else:
        por_cantidad = por_score
        descartados_tope = 0

    # 4. Tope de caracteres (solo si max_caracteres > 0; el primero entra siempre).
    if max_caracteres > 0 and por_cantidad:
        evidencia: list[ResultadoBusqueda] = [por_cantidad[0]]
        acumulado = len(por_cantidad[0].fragmento)
        for item in por_cantidad[1:]:
            largo = len(item.fragmento)
            if acumulado + largo <= max_caracteres:
                evidencia.append(item)
                acumulado += largo
            else:
                descartados_tope += 1
    else:
        evidencia = list(por_cantidad)

    return SeleccionEvidencia(
        evidencia=evidencia,
        descartados_duplicado=descartados_duplicado,
        descartados_score=descartados_score,
        descartados_tope=descartados_tope,
    )


def seleccionar_evidencia_con_config(
    fragmentos: Sequence[ResultadoBusqueda],
) -> SeleccionEvidencia:
    """Ejecuta `seleccionar_evidencia` leyendo los parámetros activos de `settings`."""
    return seleccionar_evidencia(
        fragmentos,
        score_minimo=settings.evidencia_score_minimo,
        max_fragmentos=settings.evidencia_max_fragmentos,
        max_caracteres=settings.evidencia_max_caracteres,
    )
