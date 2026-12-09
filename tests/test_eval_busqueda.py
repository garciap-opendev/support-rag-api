"""Tests unitarios puros para eval/busqueda.py (M2-08).

No requiere PostgreSQL, PDFs de manuales ni el modelo de embeddings.
"""

from pathlib import Path

import pytest

from eval import busqueda as eb


# --- Configuración de chunking ---------------------------------------------------------------


def test_parsear_configuracion_chunking_valida() -> None:
    assert eb.parsear_configuracion_chunking("500:100") == eb.ConfiguracionChunking(500, 100)
    assert eb.parsear_configuracion_chunking("800, 150") == eb.ConfiguracionChunking(800, 150)
    assert eb.parsear_configuracion_chunking("600:0") == eb.ConfiguracionChunking(600, 0)
    assert eb.ConfiguracionChunking(500, 100).etiqueta == "500/100"


@pytest.mark.parametrize(
    "raw",
    ["", "500", "500:100:20", "abc:100", "0:0", "-10:0", "500:-1", "500:500", "500:600"],
)
def test_parsear_configuracion_chunking_invalida(raw: str) -> None:
    with pytest.raises(ValueError):
        eb.parsear_configuracion_chunking(raw)


def test_configuracion_chunking_rechaza_booleanos() -> None:
    with pytest.raises(ValueError):
        eb.ConfiguracionChunking(True, 0)
    with pytest.raises(ValueError):
        eb.ConfiguracionChunking(500, False)


def test_resolver_configuraciones_prioridad_y_conflicto() -> None:
    por_defecto = eb._resolver_configuraciones(
        configs_cli=None,
        chunk_size_cli=None,
        chunk_overlap_cli=None,
        default_chunk_size=500,
        default_chunk_overlap=100,
    )
    assert por_defecto == [eb.ConfiguracionChunking(500, 100)]

    con_flags = eb._resolver_configuraciones(
        configs_cli=None,
        chunk_size_cli=800,
        chunk_overlap_cli=150,
        default_chunk_size=500,
        default_chunk_overlap=100,
    )
    assert con_flags == [eb.ConfiguracionChunking(800, 150)]

    con_lista = eb._resolver_configuraciones(
        configs_cli=["500:100", "800:150"],
        chunk_size_cli=None,
        chunk_overlap_cli=None,
        default_chunk_size=500,
        default_chunk_overlap=100,
    )
    assert con_lista == [
        eb.ConfiguracionChunking(500, 100),
        eb.ConfiguracionChunking(800, 150),
    ]

    with pytest.raises(ValueError, match="No combine --config"):
        eb._resolver_configuraciones(
            configs_cli=["500:100"],
            chunk_size_cli=800,
            chunk_overlap_cli=None,
            default_chunk_size=500,
            default_chunk_overlap=100,
        )


# --- Filtrado y coincidencia de evidencias ---------------------------------------------------


def test_filtrar_nivel1_y_documentos_requeridos() -> None:
    preguntas = [
        {
            "id": "P001",
            "nivel": 1,
            "respuestas": [
                {"documento": "Manual_OMINT_Auditor.pdf", "evidencia": "e1"},
                {"documento": "Manual_OMINT_Supervisor.pdf", "evidencia": "e2"},
            ],
        },
        {"id": "P002", "nivel": 2, "respuestas": []},
        {
            "id": "P003",
            "nivel": 1,
            "respuestas": [{"documento": "Manual_OMINT_Auditor.pdf", "evidencia": "e3"}],
        },
    ]

    n1 = eb.filtrar_preguntas_nivel1(preguntas)
    assert [p["id"] for p in n1] == ["P001", "P003"]
    assert eb.documentos_requeridos(n1) == (
        "Manual_OMINT_Auditor.pdf",
        "Manual_OMINT_Supervisor.pdf",
    )


def test_fragmento_contiene_evidencia_normaliza_espacios_y_acepta_cualquier_entrada() -> None:
    respuestas = [
        {"evidencia": "Para esta operatoria, usá archivos de hasta 10 MB por adjunto."},
        {"evidencia": "Para los adjuntos de una auditoría, mantené el máximo operativo de 10 MB por archivo."},
    ]

    assert eb.fragmento_contiene_evidencia(
        "Regla general.\nPara esta operatoria,   usá archivos de\nhasta 10 MB por adjunto. Fin.",
        respuestas,
    )
    assert eb.fragmento_contiene_evidencia(
        "Nota: Para los adjuntos de una auditoría, mantené el máximo operativo de 10 MB por archivo.",
        respuestas,
    )
    assert not eb.fragmento_contiene_evidencia("Texto sobre débitos y alertas.", respuestas)
    assert not eb.fragmento_contiene_evidencia("", respuestas)


def test_posicion_primer_acierto_y_evidencia_disponible() -> None:
    respuestas = [{"evidencia": "Validar y subir revisa el archivo; Importar confirma la carga."}]
    fragmentos = [
        "Introducción del manual de supervisor.",
        "Otro bloque sin coincidencia.",
        "Paso 1: Validar y subir\nrevisa el archivo;  Importar confirma la carga.",
        "También incluye Validar y subir revisa el archivo; Importar confirma la carga.",
    ]

    assert eb.posicion_primer_acierto(fragmentos, respuestas) == 3
    assert eb.posicion_primer_acierto(fragmentos, respuestas, k_max=2) is None
    assert eb.posicion_primer_acierto(fragmentos, respuestas, k_max=3) == 3

    chunks_intactos = [eb.normalizar(f) for f in fragmentos]
    assert eb.evidencia_disponible_en_chunks(chunks_intactos, respuestas) is True

    chunks_cortados = [
        "Paso 1: Validar y subir revisa el archivo;",
        "Importar confirma la carga en el sistema.",
    ]
    assert eb.evidencia_disponible_en_chunks(chunks_cortados, respuestas) is False


# --- Métricas hit@k y MRR --------------------------------------------------------------------


def test_calcular_metricas_busqueda_perfectas() -> None:
    m = eb.calcular_metricas_busqueda([1, 1, 1, 1], evidencias_intactas=[True] * 4)

    assert m.total == 4
    assert m.aciertos_1 == 4
    assert m.hit_1 == pytest.approx(1.0)
    assert m.hit_3 == pytest.approx(1.0)
    assert m.hit_5 == pytest.approx(1.0)
    assert m.mrr == pytest.approx(1.0)
    assert m.sin_acierto == 0
    assert m.evidencias_cortadas == 0


def test_calcular_metricas_busqueda_caso_mixto() -> None:
    # 5 preguntas: pos 1 (RR=1), pos 2 (RR=0.5), pos 3 (RR=1/3), pos 5 (RR=0.2), fallo (RR=0)
    posiciones = [1, 2, 3, 5, None]
    intactas = [True, True, True, True, False]

    m = eb.calcular_metricas_busqueda(posiciones, evidencias_intactas=intactas, k_evaluado=5)

    assert m.total == 5
    assert m.aciertos_1 == 1
    assert m.hit_1 == pytest.approx(1 / 5)
    assert m.aciertos_3 == 3
    assert m.hit_3 == pytest.approx(3 / 5)
    assert m.aciertos_5 == 4
    assert m.hit_5 == pytest.approx(4 / 5)
    assert m.mrr == pytest.approx((1.0 + 0.5 + 1 / 3 + 0.2 + 0.0) / 5)
    assert m.sin_acierto == 1
    assert m.evidencias_cortadas == 1


def test_calcular_metricas_busqueda_posicion_mayor_a_k_es_fallo() -> None:
    m = eb.calcular_metricas_busqueda([1, 6], k_evaluado=5)

    assert m.aciertos_1 == 1
    assert m.aciertos_5 == 1
    assert m.sin_acierto == 1
    assert m.mrr == pytest.approx(0.5)


@pytest.mark.parametrize(
    ("posiciones", "intactas", "k"),
    [
        ([], None, 5),
        ([0], None, 5),
        ([-1], None, 5),
        ([True], None, 5),
        ([1, 2], [True], 5),
        ([1], None, 3),
    ],
)
def test_calcular_metricas_busqueda_valida_entradas(
    posiciones: list,
    intactas: list | None,
    k: int,
) -> None:
    with pytest.raises(ValueError):
        eb.calcular_metricas_busqueda(posiciones, evidencias_intactas=intactas, k_evaluado=k)


# --- Validaciones de CLI (sin base de datos) -------------------------------------------------


def test_cli_rechaza_k_menor_a_5(capsys: pytest.CaptureFixture[str]) -> None:
    codigo = eb.main(["--k", "3"])
    assert codigo == 1
    assert "--k debe ser mayor o igual a 5" in capsys.readouterr().err


def test_cli_rechaza_chunk_size_sin_manuales(capsys: pytest.CaptureFixture[str]) -> None:
    codigo = eb.main(["--chunk-size", "800"])
    assert codigo == 1
    assert "requieren --manuales" in capsys.readouterr().err


def test_cli_reporta_manuales_faltantes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    codigo = eb.main(["--manuales", str(tmp_path)])
    assert codigo == 1
    assert "Faltan manuales" in capsys.readouterr().err
