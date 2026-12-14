"""Tests unitarios puros para la comparativa de evidencia (eval/comparativa.py y comparativa_fragmentos.py).

No requiere Laya, PostgreSQL ni archivos de manuales.
"""

from __future__ import annotations

from collections import Counter
import csv
import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.services.busqueda import ResultadoBusqueda
from eval import casos_oro as co
from eval import comparativa as comp
from eval import comparativa_fragmentos as cf
from eval.metricas import generar_umbrales


def _caso_frag(
    id_: str,
    categoria: str,
    espera_evidencia: bool,
    best_score: float | None = 0.85,
    fuente_en_topk: bool | None = None,
) -> comp.CasoFragmentos:
    return comp.CasoFragmentos(
        id=id_,
        pregunta=f"pregunta {id_}",
        categoria=categoria,
        espera_evidencia=espera_evidencia,
        best_score=best_score,
        fuente_en_topk=fuente_en_topk,
        fragmentos=(),
    )


# --- Detección de pares F015–F020 y split estratificado 60/40 --------------------------------


def test_detectar_pares_ruido_en_145_casos_reales() -> None:
    casos = co.cargar_todos_los_casos()
    pares = comp.detectar_pares_ruido(casos)

    assert pares == {
        "F015": "P011",
        "F016": "P014",
        "F017": "P035",
        "F018": "P045",
        "F019": "P063",
        "F020": "P015",
    }


def test_split_estratificado_reproducible_proporcion_y_pares_juntos() -> None:
    casos = co.cargar_todos_los_casos()
    pares = comp.detectar_pares_ruido(casos)

    split1 = comp.generar_split_estratificado(casos, pares, proporcion_train=0.6, semilla=42)
    split2 = comp.generar_split_estratificado(casos, pares, proporcion_train=0.6, semilla=42)

    assert split1 == split2
    assert set(split1.keys()) == {c.id for c in casos}
    assert set(split1.values()) == {"train", "test"}

    # Los pares F015–F020 van siempre del mismo lado que su pregunta origen de M2-07.
    for id_ruido, id_origen in pares.items():
        assert split1[id_ruido] == split1[id_origen], f"{id_ruido} y {id_origen} quedaron separados"

    # Todas las categorías quedan representadas en train y test cerca de 60/40.
    for cat in co.CATEGORIAS:
        cat_casos = [c for c in casos if c.categoria == cat]
        n_train = sum(1 for c in cat_casos if split1[c.id] == "train")
        n_test = len(cat_casos) - n_train
        assert n_train >= 1
        assert n_test >= 1
        assert n_train == int(len(cat_casos) * 0.6 + 0.5)

    # `repo_md` conserva casos con evidencia y sin evidencia en ambos conjuntos.
    repo_md = [c for c in casos if c.categoria == "repo_md"]
    for conjunto in ("train", "test"):
        sub = [c for c in repo_md if split1[c.id] == conjunto]
        assert any(c.espera_evidencia for c in sub)
        assert any(not c.espera_evidencia for c in sub)

    conteo_global = Counter(split1.values())
    assert conteo_global["train"] + conteo_global["test"] == 145
    assert conteo_global["train"] == 89
    assert conteo_global["test"] == 56


@pytest.mark.parametrize("semilla", [0, 1, 7, 42, 99, 2026])
def test_pares_f015_f020_nunca_se_separan_en_distintas_semillas(semilla: int) -> None:
    casos = co.cargar_todos_los_casos()
    pares = comp.detectar_pares_ruido(casos)

    split = comp.generar_split_estratificado(casos, pares, proporcion_train=0.6, semilla=semilla)
    for id_ruido, id_origen in pares.items():
        assert split[id_ruido] == split[id_origen]


def test_split_valida_parametros_y_pares() -> None:
    casos = [_caso_frag("P001", "respondible", True), _caso_frag("F015", "mezclada_con_ruido", True)]

    with pytest.raises(ValueError, match="proporcion_train"):
        comp.generar_split_estratificado(casos, {}, proporcion_train=1.0)

    with pytest.raises(ValueError, match="id inexistente"):
        comp.generar_split_estratificado(casos, {"F015": "P999"})


# --- Ajuste de Laya solo con train, umbral fijo 0.865 y métricas en test ---------------------


def test_ajuste_laya_usa_solo_train_y_no_mira_test() -> None:
    # En train, el mejor umbral sobre P(ticket) es 0.30 (separa 0.10/0.25 de 0.30/0.80).
    reales_train = [1, 1, 2, 2]
    probs_train = [0.10, 0.25, 0.30, 0.80]
    umbrales_prob = generar_umbrales(0.05, 0.95, 0.05)

    # Test A y Test B tienen probabilidades opuestas (Test B favorecería otro umbral si se filtrara).
    reales_test = [1, 1, 2, 2]
    probs_test_a = [0.05, 0.20, 0.35, 0.90]
    probs_test_b = [0.90, 0.40, 0.20, 0.10]

    res_a = comp.ajustar_y_evaluar_metodo(
        "laya",
        reales_train,
        probs_train,
        reales_test,
        probs_test_a,
        umbrales_prob,
        modo="probabilidad",
    )
    res_b = comp.ajustar_y_evaluar_metodo(
        "laya",
        reales_train,
        probs_train,
        reales_test,
        probs_test_b,
        umbrales_prob,
        modo="probabilidad",
    )

    assert res_a.umbral == pytest.approx(0.30)
    assert res_a.umbral == pytest.approx(res_b.umbral)
    assert res_a.metricas_test.exactitud_balanceada == pytest.approx(1.0)
    assert res_b.metricas_test.exactitud_balanceada == pytest.approx(0.0)


def test_metricas_laya_y_umbral_fijo_0865() -> None:
    reales_train = [1, 1, 1, 2, 2, 2]
    probs_train = [0.05, 0.10, 0.15, 0.35, 0.60, 0.85]
    reales_test = [1, 1, 2, 2]
    probs_test = [0.12, 0.40, 0.30, 0.90]
    umbrales_prob = generar_umbrales(0.05, 0.95, 0.05)

    res_laya = comp.ajustar_y_evaluar_metodo(
        "laya",
        reales_train,
        probs_train,
        reales_test,
        probs_test,
        umbrales_prob,
        modo="probabilidad",
    )
    # Con probs_train, umbrales 0.20..0.35 logran exactitud balanceada 1.0 (max toma el primero: 0.20).
    assert res_laya.umbral == pytest.approx(0.20)
    # Con u=0.20 sobre probs_test [0.12, 0.40, 0.30, 0.90] -> pred [1, 2, 2, 2]
    # Reales [1, 1, 2, 2] -> TP=2, TN=1, FP=1, FN=0
    assert res_laya.predichos_test == (1, 2, 2, 2)
    assert res_laya.metricas_test.recall_n2 == pytest.approx(1.0)
    assert res_laya.metricas_test.precision_n2 == pytest.approx(2 / 3)
    assert res_laya.metricas_test.exactitud_balanceada == pytest.approx(0.75)

    # Umbral fijo 0.865 con un caso sin resultados (best_score=None -> score_seguro=-1.0 -> falta evidencia)
    scores_fijo = [
        comp.score_seguro(0.87),
        comp.score_seguro(0.8649),
        comp.score_seguro(None),
        comp.score_seguro(0.88),
    ]
    res_fijo = comp.evaluar_umbral_fijo("umbral_0865", [1, 1, 2, 2], scores_fijo, 0.865, modo="score")
    assert res_fijo.predichos_test == (1, 2, 2, 1)
    assert res_fijo.metricas_test.matriz.tp == 1
    assert res_fijo.metricas_test.matriz.tn == 1
    assert res_fijo.metricas_test.matriz.fp == 1
    assert res_fijo.metricas_test.matriz.fn == 1


# --- Validación cruzada 5-fold agrupada ------------------------------------------------------


def test_validacion_cruzada_agrupada_mantiene_pares_y_es_reproducible() -> None:
    casos = co.cargar_todos_los_casos()
    pares = comp.detectar_pares_ruido(casos)
    # Probabilidades separables: evidencia=0.10, falta=0.80
    valores = [0.10 if c.espera_evidencia else 0.80 for c in casos]
    umbrales = generar_umbrales(0.05, 0.95, 0.05)

    cv1 = comp.validacion_cruzada_agrupada(
        casos, valores, umbrales, modo="probabilidad", pares_ruido=pares, k_folds=5, semilla=42
    )
    cv2 = comp.validacion_cruzada_agrupada(
        casos, valores, umbrales, modo="probabilidad", pares_ruido=pares, k_folds=5, semilla=42
    )

    assert cv1 == cv2
    assert cv1.k_folds == 5
    assert len(cv1.umbrales_por_fold) == 5
    assert cv1.metricas_oof.exactitud_balanceada == pytest.approx(1.0)
    assert cv1.metricas_oof.recall_n2 == pytest.approx(1.0)
    assert cv1.metricas_oof.precision_n2 == pytest.approx(1.0)


# --- Tabla por categoría, tasa fuente_en_topk y guardado de CSV/JSONL ------------------------


def test_tabla_por_categoria_y_tasa_fuente_topk() -> None:
    casos_test = [
        _caso_frag("P001", "respondible", True, 0.90, fuente_en_topk=True),
        _caso_frag("P002", "respondible", True, 0.84, fuente_en_topk=False),
        _caso_frag("P085", "pedido_accion", False, 0.87, fuente_en_topk=None),
        _caso_frag("F028", "sin_sentido", False, 0.87, fuente_en_topk=None),
        _caso_frag("F021", "repo_md", True, 0.91, fuente_en_topk=True),
        _caso_frag("F026", "repo_md", False, 0.80, fuente_en_topk=None),
    ]
    # Reales en nivel: [1, 1, 2, 2, 1, 2]
    preds = {
        "umbral_0865": [1, 2, 1, 1, 1, 2],  # resp 1/2, pedido 0/1, sin_sentido 0/1, repo_md 2/2
        "laya": [1, 1, 2, 1, 1, 2],         # resp 2/2, pedido 1/1, sin_sentido 0/1, repo_md 2/2
    }

    filas = comp.calcular_tabla_por_categoria(casos_test, preds)
    assert [f.categoria for f in filas] == ["respondible", "pedido_accion", "sin_sentido", "repo_md"]

    por_cat = {f.categoria: f for f in filas}
    assert por_cat["respondible"].casos_test == 2
    assert por_cat["respondible"].aciertos == {"umbral_0865": 1, "laya": 2}
    assert por_cat["respondible"].porcentajes["umbral_0865"] == pytest.approx(50.0)
    assert por_cat["respondible"].porcentajes["laya"] == pytest.approx(100.0)
    assert por_cat["pedido_accion"].aciertos == {"umbral_0865": 0, "laya": 1}
    assert por_cat["sin_sentido"].aciertos == {"umbral_0865": 0, "laya": 0}
    assert por_cat["repo_md"].aciertos == {"umbral_0865": 2, "laya": 2}

    con_fuente, total_resp, pct = comp.calcular_tasa_fuente_topk(casos_test)
    assert (con_fuente, total_resp) == (2, 3)
    assert pct == pytest.approx(200.0 / 3.0)


def test_guardar_split_y_comparativa_csv_sin_texto_manuales(tmp_path: Path) -> None:
    casos = [
        _caso_frag("P001", "respondible", True, 0.90, True),
        _caso_frag("F028", "sin_sentido", False, 0.87, None),
    ]
    split = {"P001": "train", "F028": "test"}
    ruta_split = tmp_path / "comparativa_split.csv"
    comp.guardar_split_csv(ruta_split, casos, split)

    with ruta_split.open(encoding="utf-8", newline="") as fh:
        filas_split = list(csv.DictReader(fh))
    assert filas_split == [
        {"id": "P001", "conjunto": "train"},
        {"id": "F028", "conjunto": "test"},
    ]

    ruta_comp = tmp_path / "comparativa.csv"
    comp.guardar_comparativa_csv(
        ruta_comp,
        [casos[1]],
        {
            "umbral_0865": [1],
            "laya": [1],
        },
    )
    with ruta_comp.open(encoding="utf-8", newline="") as fh:
        filas_comp = list(csv.DictReader(fh))
    assert list(filas_comp[0].keys()) == list(comp.COLUMNAS_COMPARATIVA_CSV)
    assert list(comp.COLUMNAS_COMPARATIVA_CSV) == [
        "id",
        "categoria",
        "espera_evidencia",
        "umbral_0865",
        "laya",
    ]
    assert filas_comp == [
        {
            "id": "F028",
            "categoria": "sin_sentido",
            "espera_evidencia": "false",
            "umbral_0865": "true",
            "laya": "true",
        }
    ]


def test_serializacion_y_lectura_fragmentos_casos_jsonl(tmp_path: Path) -> None:
    fuente = co.FuenteEsperada(
        documento="docs/etiquetas-y-bultos.md",
        seccion="Límites de peso y volumen",
        evidencia="Cada bulto admite un peso máximo de 30 kg",
    )
    caso = co.CasoOro("F023", "¿peso máximo?", "repo_md", True, (fuente,))
    frags = [
        ResultadoBusqueda(
            fragmento="Cada bulto admite un peso máximo de 30 kg y un lado mayor de hasta 120 cm.",
            score=0.912345,
            document_id=uuid4(),
            filename="etiquetas-y-bultos.md",
            source="github",
            repo="eval/repo-prueba",
            path="docs/etiquetas-y-bultos.md",
            pagina=1,
            chunk_index=0,
        )
    ]

    ruta = tmp_path / "fragmentos_casos.jsonl"
    cf.guardar_fragmentos_casos(ruta, [caso], {"F023": frags}, k=5)

    crudo = json.loads(ruta.read_text(encoding="utf-8").strip())
    assert crudo["id"] == "F023"
    assert crudo["categoria"] == "repo_md"
    assert crudo["espera_evidencia"] is True
    assert crudo["best_score"] == pytest.approx(0.912345)
    assert crudo["fuente_en_topk"] is True
    assert len(crudo["fragmentos"]) == 1
    assert crudo["fragmentos"][0]["documento"] == "docs/etiquetas-y-bultos.md"
    assert crudo["fragmentos"][0]["score"] == pytest.approx(0.912345)

    leidos = comp.cargar_fragmentos_casos(ruta)
    assert len(leidos) == 1
    assert leidos[0].id == "F023"
    assert leidos[0].fuente_en_topk is True
    assert leidos[0].fragmentos[0]["texto"].startswith("Cada bulto")
