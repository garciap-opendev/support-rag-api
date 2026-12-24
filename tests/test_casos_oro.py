"""Tests unitarios para casos de oro funcionales (eval/casos_oro.py).

No requiere PostgreSQL, PDFs de manuales ni modelo de embeddings real:
usa fragmentos y un evaluador de evidencia falsos.
"""

from collections import Counter
from collections.abc import Sequence
import copy
import csv
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app.services.busqueda import ResultadoBusqueda
from app.services.chunker import chunk_pages
from app.services.evidencia import DecisionEvidencia, EvaluadorEvidencia, MotivoEvidencia
from app.services.md_extractor import extract_text_from_md
from eval import casos_oro as co
from eval.validar_preguntas import leer_preguntas


def _fragmento_fake(
    *,
    texto: str,
    score: float = 0.9,
    filename: str = "Manual_OMINT_Auditor.pdf",
    source: str = "upload",
    repo: str | None = None,
    path: str | None = None,
    pagina: int | None = 1,
    chunk_index: int = 0,
    chunk_id: UUID | None = None,
) -> ResultadoBusqueda:
    return ResultadoBusqueda(
        fragmento=texto,
        score=score,
        document_id=uuid4(),
        filename=filename,
        source=source,
        repo=repo,
        path=path,
        pagina=pagina,
        chunk_index=chunk_index,
        chunk_id=chunk_id or uuid4(),
    )


@dataclass
class _EvaluadorFake(EvaluadorEvidencia):
    """Evaluador determinista por pregunta para probar la regla PASS/FAIL."""

    decisiones: dict[str, tuple[bool, float | None]]

    def evaluar(
        self,
        pregunta: str,
        resultados: Sequence[ResultadoBusqueda],
    ) -> DecisionEvidencia:
        del resultados
        suficiente, score = self.decisiones[pregunta]
        motivo = (
            MotivoEvidencia.SCORE_SUFICIENTE
            if suficiente
            else (
                MotivoEvidencia.SIN_RESULTADOS
                if score is None
                else MotivoEvidencia.SCORE_BAJO_UMBRAL
            )
        )
        return DecisionEvidencia(
            suficiente=suficiente,
            mejor_score=score,
            umbral=0.865,
            backend="fake",
            motivo=motivo,
        )


# --- Archivos versionados (preguntas_extra.jsonl y repo_prueba) ------------------------------


def test_archivo_preguntas_extra_utf8_sin_bom_lf_y_valido() -> None:
    datos_bytes = co.ARCHIVO_PREGUNTAS_EXTRA.read_bytes()
    assert not datos_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in datos_bytes
    texto = datos_bytes.decode("utf-8")
    assert "\\u" not in texto

    datos, errores = co.leer_preguntas_extra()
    assert errores == []
    assert co.validar_preguntas_extra(datos) == []

    por_cat = Counter(c["categoria"] for c in datos)
    assert len(datos) == 29
    assert por_cat == {
        "sin_sentido": 11,
        "mezclada_no_respondible": 6,
        "mezclada_con_ruido": 6,
        "repo_md": 6,
    }
    assert len(co.cargar_todos_los_casos()) == 145

    repo_md = [c for c in datos if c["categoria"] == "repo_md"]
    assert any(c["espera_evidencia"] for c in repo_md)
    assert any(not c["espera_evidencia"] for c in repo_md)


def test_f027_se_lee_exactamente_caracter_por_caracter() -> None:
    casos = {c.id: c for c in co.cargar_preguntas_extra()}
    esperada = "asca dwefgh6h .pñ.p 123'12l'0xlasxp´ñ{ .{.{ñ,{ñ,ñ"
    assert "F027" in casos
    assert casos["F027"].categoria == "sin_sentido"
    assert casos["F027"].espera_evidencia is False
    assert casos["F027"].pregunta == esperada


def test_evidencias_repo_md_existen_intactas_en_repo_prueba() -> None:
    casos = [c for c in co.cargar_preguntas_extra() if c.categoria == "repo_md" and c.espera_evidencia]
    assert casos

    for caso in casos:
        for fuente in caso.fuentes:
            assert fuente.documento.startswith("docs/")
            archivo = co.CARPETA_REPO_PRUEBA_DOCS / Path(fuente.documento).name
            assert archivo.is_file(), f"Falta {archivo} para {caso.id}"

            secciones = extract_text_from_md(archivo.read_bytes())
            assert any(
                fuente.seccion and f"## {fuente.seccion}" in sec.text for sec in secciones
            ), f"{caso.id}: sección {fuente.seccion!r} no encontrada en {fuente.documento}"

            chunks = chunk_pages(secciones, chunk_size=500, chunk_overlap=100)
            fragmentos = [
                _fragmento_fake(
                    texto=ch.content,
                    filename=archivo.name,
                    source="github",
                    repo=co.REPO_PRUEBA_NOMBRE,
                    path=fuente.documento,
                    pagina=ch.page_number,
                    chunk_index=ch.chunk_index,
                )
                for ch in chunks
            ]
            assert co.fuente_en_topk(fragmentos, [fuente]), (
                f"{caso.id}: evidencia no encontrada intacta en chunks de {fuente.documento}"
            )


def test_mezclada_con_ruido_toma_fuentes_de_m2_07() -> None:
    preguntas_m2_07, errores = leer_preguntas()
    assert errores == []
    evidencias_m2_07 = {
        (r["documento"], r["evidencia"])
        for p in preguntas_m2_07
        if p["nivel"] == 1
        for r in p["respuestas"]
    }

    casos = [c for c in co.cargar_preguntas_extra() if c.categoria == "mezclada_con_ruido"]
    assert casos
    for caso in casos:
        assert caso.espera_evidencia is True
        assert caso.fuentes
        for fuente in caso.fuentes:
            assert (fuente.documento, fuente.evidencia) in evidencias_m2_07, (
                f"{caso.id}: fuente {(fuente.documento, fuente.evidencia)!r} no coincide con M2-07"
            )


# --- Validación del formato ------------------------------------------------------------------


def _set_extra_valido() -> list[dict]:
    return [
        {
            "id": "F001",
            "pregunta": "asdfghjkl",
            "categoria": "sin_sentido",
            "espera_evidencia": False,
            "respuestas": [],
        },
        {
            "id": "F002",
            "pregunta": "Che, almorcé milanesas: ¿cómo cargo un débito?",
            "categoria": "mezclada_con_ruido",
            "espera_evidencia": True,
            "respuestas": [
                {
                    "documento": "Manual_OMINT_Auditor.pdf",
                    "paginas": [12],
                    "evidencia": "Abrí Alertas. En el bloque Débitos, elegí el Motivo de débito.",
                }
            ],
        },
        {
            "id": "F003",
            "pregunta": "¿Cuál es el peso máximo por bulto?",
            "categoria": "repo_md",
            "espera_evidencia": True,
            "respuestas": [
                {
                    "documento": "docs/etiquetas-y-bultos.md",
                    "seccion": "Límites de peso y volumen",
                    "evidencia": "Cada bulto admite un peso máximo de 30 kg",
                }
            ],
        },
    ]


@pytest.mark.parametrize(
    ("mutar", "esperado"),
    [
        (lambda s: s[1].__setitem__("id", "F001"), "id repetido"),
        (lambda s: s[0].__setitem__("id", "P001"), "formato F001"),
        (lambda s: s[0].__setitem__("categoria", "inventada"), "categoria tiene que ser"),
        (lambda s: s[0].__setitem__("espera_evidencia", True), "debe tener espera_evidencia=false"),
        (lambda s: s[1].__setitem__("espera_evidencia", False), "debe tener espera_evidencia=true"),
        (lambda s: s[1].__setitem__("respuestas", []), "espera_evidencia=true exige al menos una respuesta"),
        (
            lambda s: s[0].__setitem__(
                "respuestas",
                [{"documento": "Manual_OMINT_Auditor.pdf", "paginas": [1], "evidencia": "texto"}],
            ),
            "espera_evidencia=false exige respuestas=[]",
        ),
        (
            lambda s: s[1]["respuestas"][0].__setitem__("seccion", "Alertas"),
            "campos desconocidos seccion",
        ),
        (
            lambda s: s[1]["respuestas"][0].__setitem__("paginas", 12),
            "paginas tiene que ser una lista de enteros >= 1",
        ),
        (
            lambda s: s[1]["respuestas"][0].__setitem__("paginas", [12, 12]),
            "paginas tiene números repetidos",
        ),
        (
            lambda s: s[2]["respuestas"][0].__setitem__("paginas", [2]),
            "campos desconocidos paginas",
        ),
        (
            lambda s: s[1]["respuestas"][0].__setitem__("evidencia", "   "),
            "evidencia tiene que ser un texto no vacío",
        ),
        (
            lambda s: s[2]["respuestas"][0].__setitem__("documento", "docs/manual.txt"),
            "tiene que terminar en .pdf o .md",
        ),
        (lambda s: s[0].__setitem__("notas", ""), "notas tiene que ser un texto no vacío"),
        (lambda s: s[0].__setitem__("notas", "   "), "notas tiene que ser un texto no vacío"),
        (lambda s: s[0].__setitem__("notas", None), "notas tiene que ser un texto no vacío"),
    ],
)
def test_validar_preguntas_extra_detecta_errores(mutar, esperado: str) -> None:
    datos = copy.deepcopy(_set_extra_valido())
    assert co.validar_preguntas_extra(datos) == []

    mutar(datos)
    errores = co.validar_preguntas_extra(datos)
    assert any(esperado in e for e in errores), errores


def test_validar_preguntas_extra_acepta_notas_opcional() -> None:
    datos = copy.deepcopy(_set_extra_valido())
    datos[0]["notas"] = "Texto real probado en /ui."
    assert co.validar_preguntas_extra(datos) == []


# --- Mapeo de M2-07 a categorías -------------------------------------------------------------


def test_mapear_pregunta_m2_07_todas_las_categorias() -> None:
    n1 = co.mapear_pregunta_m2_07(
        {
            "id": "P001",
            "pregunta": "¿qué es sin asignar?",
            "nivel": 1,
            "respuestas": [
                {
                    "documento": "Manual_OMINT_Auditor.pdf",
                    "paginas": [2],
                    "seccion": "Introducción a OMINT",
                    "evidencia": "Sin asignar Caso incorporado",
                }
            ],
            "motivo": None,
        }
    )
    assert n1.categoria == "respondible"
    assert n1.espera_evidencia is True
    assert len(n1.fuentes) == 1
    assert n1.fuentes[0].documento == "Manual_OMINT_Auditor.pdf"
    assert n1.fuentes[0].paginas == (2,)

    casos_n2 = [
        ("fuera_de_tema", "fuera_de_tema"),
        ("pedido_accion", "pedido_accion"),
        ("acceso", "requiere_humano"),
        ("error_sistema", "requiere_humano"),
        ("sin_informacion", "requiere_humano"),
    ]
    for motivo, cat_esperada in casos_n2:
        mapeado = co.mapear_pregunta_m2_07(
            {
                "id": "P099",
                "pregunta": "pregunta de prueba",
                "nivel": 2,
                "respuestas": [],
                "motivo": motivo,
            }
        )
        assert mapeado.categoria == cat_esperada
        assert mapeado.espera_evidencia is False
        assert mapeado.fuentes == ()

    with pytest.raises(ValueError, match="motivo M2-07"):
        co.mapear_pregunta_m2_07(
            {"id": "P199", "pregunta": "x", "nivel": 2, "respuestas": [], "motivo": "desconocido"}
        )

    with pytest.raises(ValueError, match="nivel M2-07"):
        co.mapear_pregunta_m2_07(
            {"id": "P200", "pregunta": "x", "nivel": 3, "respuestas": [], "motivo": None}
        )


def test_cargar_casos_m2_07_conteos_esperados() -> None:
    casos = co.cargar_casos_m2_07()
    conteo = Counter(c.categoria for c in casos)
    assert len(casos) == 116
    assert conteo == {
        "respondible": 76,
        "pedido_accion": 11,
        "requiere_humano": 22,
        "fuera_de_tema": 7,
    }


# --- fuente_en_topk para PDF y .md -----------------------------------------------------------


def test_fuente_en_topk_pdf() -> None:
    fuentes = [
        co.FuenteEsperada(
            documento="Manual_OMINT_Auditor.pdf",
            paginas=(12,),
            evidencia="Abrí Alertas. En el bloque Débitos, elegí el Motivo de débito.",
        )
    ]

    frag_ok = _fragmento_fake(
        filename="Manual_OMINT_Auditor.pdf",
        texto="Paso 1.\nAbrí Alertas.  En el bloque\nDébitos, elegí el Motivo de débito. Paso 2.",
    )
    frag_otro_doc = _fragmento_fake(
        filename="Manual_OMINT_Supervisor.pdf",
        texto="Abrí Alertas. En el bloque Débitos, elegí el Motivo de débito.",
    )
    frag_sin_evidencia = _fragmento_fake(
        filename="Manual_OMINT_Auditor.pdf",
        texto="Otra sección sin la cita esperada.",
    )

    assert co.fuente_en_topk([frag_sin_evidencia, frag_ok], fuentes) is True
    assert co.fuente_en_topk([frag_otro_doc], fuentes) is False
    assert co.fuente_en_topk([frag_sin_evidencia], fuentes) is False


def test_fuente_en_topk_md_usa_path() -> None:
    fuentes = [
        co.FuenteEsperada(
            documento="docs/integracion-webhooks.md",
            seccion="Verificación de firma HMAC",
            evidencia="Cada notificación incluye el header X-Despacho-Signature",
        )
    ]

    frag_ok = _fragmento_fake(
        filename="integracion-webhooks.md",
        source="github",
        repo="eval/repo-prueba",
        path="docs/integracion-webhooks.md",
        texto="## Verificación\nCada notificación  incluye el header\nX-Despacho-Signature con HMAC.",
    )
    frag_otra_ruta = _fragmento_fake(
        filename="integracion-webhooks.md",
        source="github",
        repo="eval/repo-prueba",
        path="archivo/integracion-webhooks.md",
        texto="Cada notificación incluye el header X-Despacho-Signature",
    )

    assert co.fuente_en_topk([frag_ok], fuentes) is True
    assert co.fuente_en_topk([frag_otra_ruta], fuentes) is False


def test_fuente_en_topk_no_mezcla_documento_de_una_fuente_con_evidencia_de_otra() -> None:
    fuentes = [
        co.FuenteEsperada(documento="Manual_OMINT_Auditor.pdf", paginas=(1,), evidencia="cita auditor"),
        co.FuenteEsperada(documento="Manual_OMINT_Supervisor.pdf", paginas=(2,), evidencia="cita supervisor"),
    ]
    frag_cruzado = _fragmento_fake(
        filename="Manual_OMINT_Auditor.pdf",
        texto="cita supervisor",
    )
    assert co.fuente_en_topk([frag_cruzado], fuentes) is False


# --- Regla PASS/FAIL (4 combinaciones + evidencia esperada con sufficient=False) -------------


@pytest.mark.parametrize(
    ("espera", "suficiente", "en_topk", "esperado"),
    [
        (False, False, None, True),   # no espera evidencia + false -> PASS
        (False, True, None, False),   # no espera evidencia + true -> FAIL
        (True, True, True, True),     # espera evidencia + true + fuente -> PASS
        (True, True, False, False),   # espera evidencia + true sin fuente -> FAIL
        (True, False, True, False),   # espera evidencia + false con fuente -> FAIL
        (True, False, False, False),  # espera evidencia + false sin fuente -> FAIL
    ],
)
def test_regla_pass_fail(
    espera: bool,
    suficiente: bool,
    en_topk: bool | None,
    esperado: bool,
) -> None:
    assert co.es_pass(espera, suficiente, en_topk) is esperado


def test_evaluar_casos_y_resumen_por_categoria(tmp_path: Path) -> None:
    fuente_pdf = co.FuenteEsperada(
        documento="Manual_OMINT_Auditor.pdf",
        paginas=(10,),
        evidencia="archivos de hasta 10 MB por adjunto",
    )
    casos = [
        co.CasoOro("P001", "preg ok", "respondible", True, (fuente_pdf,)),
        co.CasoOro("P002", "preg sin fuente", "respondible", True, (fuente_pdf,)),
        co.CasoOro("P003", "preg bajo umbral", "respondible", True, (fuente_pdf,)),
        co.CasoOro("F001", "asdf", "sin_sentido", False, ()),
        co.CasoOro("F002", "zzzz", "sin_sentido", False, ()),
    ]
    fragmentos = {
        "P001": [_fragmento_fake(filename="Manual_OMINT_Auditor.pdf", texto="Usá archivos de hasta 10 MB por adjunto.", score=0.91)],
        "P002": [_fragmento_fake(filename="Manual_OMINT_Auditor.pdf", texto="Texto sin la cita.", score=0.89)],
        "P003": [_fragmento_fake(filename="Manual_OMINT_Auditor.pdf", texto="Usá archivos de hasta 10 MB por adjunto.", score=0.864978)],
        "F001": [_fragmento_fake(texto="algo", score=0.72)],
        "F002": [_fragmento_fake(texto="algo", score=0.88)],
    }
    evaluador = _EvaluadorFake(
        decisiones={
            "preg ok": (True, 0.91),
            "preg sin fuente": (True, 0.89),
            "preg bajo umbral": (False, 0.864978),
            "asdf": (False, 0.72),
            "zzzz": (True, 0.88),
        }
    )

    resultados = co.evaluar_casos(casos, fragmentos, evaluador)
    por_id = {r.caso.id: r for r in resultados}

    assert por_id["P001"].resultado == "PASS"
    assert por_id["P001"].fuente_en_topk is True
    assert por_id["P002"].resultado == "FAIL"
    assert por_id["P002"].fuente_en_topk is False
    assert por_id["P003"].resultado == "FAIL"
    assert por_id["F001"].resultado == "PASS"
    assert por_id["F001"].fuente_en_topk is None
    assert por_id["F002"].resultado == "FAIL"
    assert por_id["F002"].fuente_en_topk is None

    filas, total = co.resumir_por_categoria(resultados)
    assert [(f.categoria, f.casos, f.pasados, f.fallados) for f in filas] == [
        ("respondible", 3, 1, 2),
        ("sin_sentido", 2, 1, 1),
    ]
    assert filas[0].porcentaje_pass == pytest.approx(100.0 / 3)
    assert filas[1].porcentaje_pass == pytest.approx(50.0)
    assert (total.casos, total.pasados, total.fallados) == (5, 2, 3)
    assert total.porcentaje_pass == pytest.approx(40.0)

    # Verifica salida CSV, Markdown y consola
    csv_path = tmp_path / "casos_oro_umbral.csv"
    md_path = tmp_path / "casos_oro_umbral.md"
    co.guardar_csv(csv_path, resultados)
    co.guardar_markdown(
        md_path,
        resultados,
        fecha="2026-12-14",
        modelo="intfloat/multilingual-e5-small",
        k=5,
        umbral=0.865,
    )

    with csv_path.open(encoding="utf-8", newline="") as fh:
        lector = list(csv.DictReader(fh))
    assert list(lector[0].keys()) == list(co.COLUMNAS_CSV)
    assert len(lector) == 5
    assert lector[0]["resultado"] == "PASS"
    assert lector[0]["fuente_en_topk"] == "true"
    assert lector[3]["fuente_en_topk"] == ""

    md = md_path.read_text(encoding="utf-8")
    assert "2026-12-14" in md
    assert "intfloat/multilingual-e5-small" in md
    assert "`0.865`" in md
    assert "| `respondible` | 3 | 1 | 2 | 33.3% |" in md
    assert "| **Total** | **5** | **2** | **3** | **40.0%** |" in md
    assert "## FAIL (3)" in md
    assert "`0.864978`" in md

    consola = co.formatear_resumen_consola(
        resultados,
        modelo="intfloat/multilingual-e5-small",
        k=5,
        umbral=0.865,
    )
    assert "FAIL (3):" in consola
    assert "evidencia (sin fuente)" in consola
    assert "0.864978" in consola
