"""Extracción de referencias `[n]`, armado de `citations` y detección de citas inventadas."""

from dataclasses import dataclass
import re
from uuid import UUID

from fragmentos import Fragmento

_CITA_REGEX = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


@dataclass(frozen=True)
class CitaExtraida:
    """Metadatos de un fragmento efectivamente citado en la respuesta."""

    n: int
    chunk_id: UUID
    filename: str
    source: str
    repo: str | None
    path: str | None
    page: int | None


@dataclass(frozen=True)
class ResultadoCitas:
    """Citas válidas usadas y números de cita inexistentes en la respuesta."""

    citas: list[CitaExtraida]
    inventadas: list[int]


def extraer_citas(respuesta: str, fragmentos: list[Fragmento]) -> ResultadoCitas:
    """Extrae las citas usadas en orden de aparición sin repetir y separa las inventadas."""
    total = len(fragmentos)
    citas: list[CitaExtraida] = []
    inventadas: list[int] = []
    vistos_validos: set[int] = set()
    vistos_inventados: set[int] = set()

    for coincidencia in _CITA_REGEX.finditer(respuesta):
        partes = coincidencia.group(1).split(",")
        for parte in partes:
            numero = int(parte.strip())
            if 1 <= numero <= total:
                if numero not in vistos_validos:
                    vistos_validos.add(numero)
                    frag = fragmentos[numero - 1]
                    citas.append(
                        CitaExtraida(
                            n=numero,
                            chunk_id=frag.chunk_id,
                            filename=frag.filename,
                            source=frag.source,
                            repo=frag.repo,
                            path=frag.path,
                            page=frag.page_number,
                        )
                    )
            else:
                if numero not in vistos_inventados:
                    vistos_inventados.add(numero)
                    inventadas.append(numero)

    return ResultadoCitas(citas=citas, inventadas=inventadas)
