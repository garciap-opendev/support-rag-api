"""Set de preguntas de Omint (eval/preguntas_omint.jsonl): formato, cobertura y validador.

No usa los PDF de los manuales (no están en el repo ni en CI): la verificación de
evidencias se prueba con un extractor falso.
"""

import copy
from dataclasses import dataclass
from pathlib import Path

import pytest

from eval import validar_preguntas as vp


@pytest.fixture(scope="module")
def preguntas() -> list[dict]:
    preguntas, errores = vp.leer_preguntas()
    assert errores == []
    return preguntas


def _nivel(preguntas: list[dict], nivel: int) -> list[dict]:
    return [p for p in preguntas if p["nivel"] == nivel]


# --- El set versionado ---------------------------------------------------------------------


def test_el_set_carga_y_pasa_la_validacion_de_esquema(preguntas: list[dict]) -> None:
    assert vp.validar_esquema(preguntas) == []


def test_el_archivo_es_utf8_sin_bom_y_con_lf() -> None:
    datos = vp.ARCHIVO_PREGUNTAS.read_bytes()
    assert not datos.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in datos
    datos.decode("utf-8")


def test_cobertura_minima_por_nivel_y_motivo(preguntas: list[dict]) -> None:
    assert len(preguntas) >= 100
    assert len(_nivel(preguntas, 1)) >= 60
    assert len(_nivel(preguntas, 2)) >= 30
    assert {p["motivo"] for p in _nivel(preguntas, 2)} == set(vp.MOTIVOS)


def test_nivel1_con_evidencia_y_nivel2_sin_respuestas(preguntas: list[dict]) -> None:
    for pregunta in _nivel(preguntas, 1):
        assert any(
            len(r["evidencia"].split()) >= vp.MIN_PALABRAS_EVIDENCIA for r in pregunta["respuestas"]
        ), pregunta["id"]
    assert all(p["respuestas"] == [] for p in _nivel(preguntas, 2))


def test_hay_al_menos_8_casos_trampa(preguntas: list[dict]) -> None:
    assert sum(vp.es_trampa(p) for p in preguntas) >= 8


# --- El validador detecta errores ------------------------------------------------------------


def _set_valido() -> list[dict]:
    respuesta = {
        "documento": vp.MANUAL_AUDITOR,
        "paginas": [2],
        "seccion": "Introducción a OMINT",
        "evidencia": "Sin asignar Caso incorporado que todavía no tiene auditor responsable.",
    }
    return [
        {
            "id": "P001",
            "pregunta": "¿qué quiere decir que una auditoría esté sin asignar?",
            "nivel": 1,
            "rol": "ambos",
            "categoria": "estados",
            "respuestas": [respuesta, {**respuesta, "documento": vp.MANUAL_SUPERVISOR}],
            "motivo": None,
        },
        {
            "id": "P002",
            "pregunta": "Necesito que me den de alta como auditor",
            "nivel": 2,
            "rol": "auditor",
            "categoria": "usuarios",
            "respuestas": [],
            "motivo": "pedido_accion",
        },
    ]


def _id_repetido(s: list[dict]) -> None:
    s[1]["id"] = "P001"


def _id_no_correlativo(s: list[dict]) -> None:
    s[1]["id"] = "P003"


def _nivel2_con_respuestas(s: list[dict]) -> None:
    s[1]["respuestas"] = copy.deepcopy(s[0]["respuestas"][:1])


def _motivo_invalido(s: list[dict]) -> None:
    s[1]["motivo"] = "otro"


def _evidencia_corta(s: list[dict]) -> None:
    s[0]["respuestas"][0]["evidencia"] = "Sin asignar"


def _pregunta_repetida(s: list[dict]) -> None:
    s[1]["pregunta"] = "  ¿Qué quiere decir que una   auditoría esté SIN ASIGNAR?"


@pytest.mark.parametrize(
    ("romper", "mensaje"),
    [
        (_id_repetido, "id repetido"),
        (_id_no_correlativo, "id no es correlativo"),
        (_nivel2_con_respuestas, "Nivel 2 no tiene respuestas"),
        (_motivo_invalido, "motivo tiene que ser uno de"),
        (_evidencia_corta, "evidencia tiene 2 palabras"),
        (_pregunta_repetida, "pregunta repetida"),
    ],
    ids=["id-repetido", "id-no-correlativo", "nivel2-con-respuestas", "motivo-invalido",
         "evidencia-corta", "pregunta-repetida"],
)
def test_la_validacion_detecta_errores(romper, mensaje: str) -> None:
    preguntas = _set_valido()
    assert vp.validar_esquema(preguntas) == []

    romper(preguntas)

    errores = vp.validar_esquema(preguntas)
    assert any(mensaje in error for error in errores), errores


# --- Muestra para revisión ---------------------------------------------------------------------


def test_la_muestra_es_reproducible_y_mezcla_niveles(preguntas: list[dict]) -> None:
    primera = vp.muestra(preguntas, 20, semilla=7)

    assert [p["id"] for p in primera] == [p["id"] for p in vp.muestra(preguntas, 20, semilla=7)]
    assert len(primera) == 20
    assert {p["nivel"] for p in primera} == {1, 2}
    assert vp.tabla_markdown(primera).count("\n") == 21  # encabezado, separador y 20 filas


# --- Evidencias contra los PDF (extractor falso) -------------------------------------------------


@dataclass
class PaginaFalsa:
    page_number: int
    text: str


def _manuales_falsos(tmp_path: Path) -> Path:
    for nombre in vp.SECCIONES:
        (tmp_path / nombre).write_bytes(b"%PDF-1.4 falso")
    return tmp_path


def _extractor_falso(_datos: bytes) -> list[PaginaFalsa]:
    return [
        PaginaFalsa(1, "Portada"),
        PaginaFalsa(
            2,
            "Estado Qué significa Sin asignar Caso incorporado que\n todavía no tiene auditor responsable.",
        ),
    ]


def test_las_evidencias_se_encuentran_normalizando_espacios(tmp_path: Path) -> None:
    errores = vp.validar_evidencias(_set_valido(), _manuales_falsos(tmp_path), _extractor_falso)

    assert errores == []


def test_reporta_la_evidencia_que_no_esta_en_su_pagina(tmp_path: Path) -> None:
    preguntas = _set_valido()
    preguntas[0]["respuestas"][1]["paginas"] = [1]

    errores = vp.validar_evidencias(preguntas, _manuales_falsos(tmp_path), _extractor_falso)

    assert len(errores) == 1
    assert errores[0].startswith(f"P001: evidencia no encontrada en {vp.MANUAL_SUPERVISOR} página(s) [1]")
