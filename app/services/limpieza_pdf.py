"""Limpieza pura de encabezados, pies y números de página repetidos en PDFs.

No depende de `pypdf`: recibe por cada página su texto plano y las líneas extraídas
en modo layout, detecta patrones repetidos en la mayoría de las páginas y los quita
del texto plano sin alterar el resto del contenido.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
import re

PROPORCION_MINIMA_PAGINAS = 0.7
MIN_PAGINAS_LIMPIEZA = 3
MAX_LARGO_LINEA_REPETIDA = 120

_DIGITOS_RE = re.compile(r"\d+")
_NUMERO_PAGINA_RE = re.compile(r"\d+\s*/\s*(\d+)")
_TOKEN_NORMALIZADO_RE = re.compile(r"(#| )")


@dataclass(frozen=True)
class ResultadoLimpiezaPDF:
    """Resultado de la limpieza sobre las páginas de un PDF."""

    paginas: list[tuple[int, str]]
    paginas_totales: int
    paginas_limpiadas: int
    lineas_repetidas: int
    numero_pagina: bool

    @property
    def textos(self) -> list[str]:
        """Textos limpios de las páginas no vacías, en orden."""
        return [texto for _, texto in self.paginas]


def normalizar_linea_layout(linea: str) -> str:
    """Normaliza una línea de layout: minúsculas, secuencias de dígitos a `#` y espacios colapsados."""
    colapsada = " ".join(linea.strip().lower().split())
    if not colapsada:
        return ""
    return _DIGITOS_RE.sub("#", colapsada)


def _compilar_patron_linea(linea_normalizada: str) -> re.Pattern[str]:
    """Compila una regex case-insensitive a partir de una línea normalizada."""
    partes: list[str] = []
    for token in _TOKEN_NORMALIZADO_RE.split(linea_normalizada):
        if not token:
            continue
        if token == "#":
            partes.append(r"\d+")
        elif token == " ":
            partes.append(r"\s+")
        else:
            partes.append(re.escape(token))
    patron = r"(?<!\w)" + "".join(partes) + r"(?!\w)"
    return re.compile(patron, re.IGNORECASE)


def _compilar_patron_numero_pagina(denominador: str) -> re.Pattern[str]:
    """Compila la regex para números de página `<n> / <denominador>`."""
    return re.compile(rf"(?<!\w)\d+\s*/\s*{re.escape(denominador)}(?!\w)")


def limpiar_repetidos(
    paginas: Sequence[tuple[str, Sequence[str]]],
) -> ResultadoLimpiezaPDF:
    """Elimina encabezados, pies y números de página repetidos del texto plano.

    Cada elemento de `paginas` es `(texto_plano, lineas_layout)` en orden de página
    (numeradas desde `1`). Devuelve las páginas que conservan texto junto con
    contadores para logging sin contenido.
    """
    total_paginas = len(paginas)
    if total_paginas < MIN_PAGINAS_LIMPIEZA:
        sin_limpieza = [
            (numero, colapsado)
            for numero, (texto_plano, _) in enumerate(paginas, start=1)
            if (colapsado := " ".join(texto_plano.split()))
        ]
        return ResultadoLimpiezaPDF(
            paginas=sin_limpieza,
            paginas_totales=total_paginas,
            paginas_limpiadas=0,
            lineas_repetidas=0,
            numero_pagina=False,
        )

    conteo_lineas: Counter[str] = Counter()
    conteo_denominadores: Counter[str] = Counter()

    for _, lineas_layout in paginas:
        lineas_en_pagina: set[str] = set()
        denominadores_en_pagina: set[str] = set()
        for linea in lineas_layout:
            limpia = linea.strip()
            if not limpia:
                continue
            coincidencia_num = _NUMERO_PAGINA_RE.fullmatch(limpia)
            if coincidencia_num:
                denominadores_en_pagina.add(coincidencia_num.group(1))
            normalizada = normalizar_linea_layout(limpia)
            if normalizada:
                lineas_en_pagina.add(normalizada)
        conteo_lineas.update(lineas_en_pagina)
        conteo_denominadores.update(denominadores_en_pagina)

    lineas_repetidas = sorted(
        (
            linea
            for linea, conteo in conteo_lineas.items()
            if conteo / total_paginas >= PROPORCION_MINIMA_PAGINAS
            and len(linea) <= MAX_LARGO_LINEA_REPETIDA
            and any(ch.isalpha() for ch in linea)
        ),
        key=len,
        reverse=True,
    )
    denominadores = sorted(
        (
            denom
            for denom, conteo in conteo_denominadores.items()
            if conteo / total_paginas >= PROPORCION_MINIMA_PAGINAS
        ),
        key=len,
        reverse=True,
    )

    patrones_lineas = [_compilar_patron_linea(linea) for linea in lineas_repetidas]
    patrones_pagina = [_compilar_patron_numero_pagina(denom) for denom in denominadores]

    paginas_limpias: list[tuple[int, str]] = []
    paginas_limpiadas = 0

    for numero, (texto_plano, _) in enumerate(paginas, start=1):
        texto = " ".join(texto_plano.split())
        if not texto:
            continue

        modificada = False
        for patron in patrones_lineas:
            texto, reemplazos = patron.subn(" ", texto, count=1)
            if reemplazos:
                modificada = True
        for patron in patrones_pagina:
            texto, reemplazos = patron.subn(" ", texto, count=1)
            if reemplazos:
                modificada = True

        texto = " ".join(texto.split())
        if modificada:
            paginas_limpiadas += 1
        if texto:
            paginas_limpias.append((numero, texto))

    return ResultadoLimpiezaPDF(
        paginas=paginas_limpias,
        paginas_totales=total_paginas,
        paginas_limpiadas=paginas_limpiadas,
        lineas_repetidas=len(lineas_repetidas),
        numero_pagina=bool(denominadores),
    )
