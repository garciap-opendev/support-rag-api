"""Pruebas unitarias de numeración y extracción de citas en `citas.py`."""

from uuid import UUID

from citas import extraer_citas
from fragmentos import Fragmento


def _armar_fragmentos(cantidad: int) -> list[Fragmento]:
    return [
        Fragmento(
            chunk_id=UUID(f"00000000-0000-0000-0000-{i:012d}"),
            content=f"Contenido {i}",
            page_number=i,
            chunk_index=0,
            filename=f"Doc_{i}.pdf",
            source="upload",
            repo=None,
            path=None,
        )
        for i in range(1, cantidad + 1)
    ]


def test_extraer_citas_respeta_orden_de_aparicion_y_sin_repetir() -> None:
    fragmentos = _armar_fragmentos(3)
    texto = "Primero revise el anexo [3], luego la portada [1] y confirme en [3]."

    resultado = extraer_citas(texto, fragmentos)

    assert [c.n for c in resultado.citas] == [3, 1]
    assert [c.filename for c in resultado.citas] == ["Doc_3.pdf", "Doc_1.pdf"]
    assert resultado.inventadas == []


def test_detecta_citas_inventadas_fuera_de_rango_sin_repetir() -> None:
    fragmentos = _armar_fragmentos(5)
    texto = "Según el procedimiento [2], consulte también [7], [0] y nuevamente [7]."

    resultado = extraer_citas(texto, fragmentos)

    assert [c.n for c in resultado.citas] == [2]
    assert resultado.inventadas == [7, 0]


def test_respuesta_sin_citas_devuelve_listas_vacias() -> None:
    fragmentos = _armar_fragmentos(2)
    resultado = extraer_citas(
        "No cuento con información suficiente en la documentación disponible.",
        fragmentos,
    )

    assert resultado.citas == []
    assert resultado.inventadas == []


def test_soporta_citas_agrupadas_con_coma() -> None:
    fragmentos = _armar_fragmentos(3)
    resultado = extraer_citas("Verifique ambos requisitos [2, 1] y [9].", fragmentos)

    assert [c.n for c in resultado.citas] == [2, 1]
    assert resultado.inventadas == [9]
