"""Tests unitarios puros para la comparativa de evidencia (eval/comparativa.py y comparativa_fragmentos.py).

No requiere Laya, PostgreSQL ni archivos de manuales.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.services.busqueda import ResultadoBusqueda
from eval import casos_oro as co
from eval import comparativa as comp
from eval import comparativa_fragmentos as cf
from eval.metricas import calcular_metricas, generar_umbrales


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


# --- Detección de pares F015–F020 y folds agrupados 5-fold -----------------------------------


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


def test_asignar_folds_agrupados_reproducible_balanceado_y_pares_juntos() -> None:
    casos = co.cargar_todos_los_casos()
    pares = comp.detectar_pares_ruido(casos)

    folds1 = comp.asignar_folds_agrupados(casos, pares, k_folds=5, semilla=42)
    folds2 = comp.asignar_folds_agrupados(casos, pares, k_folds=5, semilla=42)

    assert folds1 == folds2
    assert len(folds1) == 5

    # Todos los 145 índices quedan cubiertos exactamente una vez y balanceados (29 por fold).
    todos = [idx for fold in folds1 for idx in fold]
    assert len(todos) == len(casos) == 145
    assert set(todos) == set(range(145))
    assert all(len(fold) == 29 for fold in folds1)

    # Cada par F015–F020 queda siempre en el mismo fold que su pregunta origen de M2-07.
    fold_por_id = {
        casos[idx].id: num_fold
        for num_fold, fold in enumerate(folds1)
        for idx in fold
    }
    for id_ruido, id_origen in pares.items():
        assert (
            fold_por_id[id_ruido] == fold_por_id[id_origen]
        ), f"{id_ruido} y {id_origen} quedaron en folds distintos"


@pytest.mark.parametrize("semilla", [0, 1, 7, 42, 99, 2026])
def test_pares_f015_f020_nunca_se_separan_en_folds_cv(semilla: int) -> None:
    casos = co.cargar_todos_los_casos()
    pares = comp.detectar_pares_ruido(casos)

    folds = comp.asignar_folds_agrupados(casos, pares, k_folds=5, semilla=semilla)
    fold_por_id = {
        casos[idx].id: num_fold
        for num_fold, fold in enumerate(folds)
        for idx in fold
    }
    for id_ruido, id_origen in pares.items():
        assert fold_por_id[id_ruido] == fold_por_id[id_origen]


def test_validacion_cruzada_valida_parametros_y_pares() -> None:
    casos = [
        _caso_frag("P001", "respondible", True),
        _caso_frag("F015", "mezclada_con_ruido", True),
        _caso_frag("P079", "pedido_accion", False),
    ]
    umbrales = generar_umbrales(0.1, 0.9, 0.1)

    with pytest.raises(ValueError, match="k_folds"):
        comp.validacion_cruzada_agrupada(
            casos, [0.1, 0.2, 0.8], umbrales, modo="probabilidad", pares_ruido={}, k_folds=1
        )

    with pytest.raises(ValueError, match="mismo largo"):
        comp.validacion_cruzada_agrupada(
            casos, [0.1, 0.2], umbrales, modo="probabilidad", pares_ruido={}, k_folds=2
        )

    with pytest.raises(ValueError, match="vacía"):
        comp.validacion_cruzada_agrupada(
            casos, [0.1, 0.2, 0.8], [], modo="probabilidad", pares_ruido={}, k_folds=2
        )

    with pytest.raises(ValueError, match="id inexistente"):
        comp.validacion_cruzada_agrupada(
            casos,
            [0.1, 0.2, 0.8],
            umbrales,
            modo="probabilidad",
            pares_ruido={"F015": "P999"},
            k_folds=2,
        )


# --- Validación cruzada out-of-fold y umbral fijo 0.865 --------------------------------------


def test_validacion_cruzada_agrupada_es_reproducible_y_devuelve_decisiones_oof() -> None:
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
    assert len(cv1.predichos_oof) == 145
    assert cv1.metricas_oof.exactitud_balanceada == pytest.approx(1.0)
    assert cv1.metricas_oof.recall_n2 == pytest.approx(1.0)
    assert cv1.metricas_oof.precision_n2 == pytest.approx(1.0)

    reales = [comp.nivel_desde_evidencia(c.espera_evidencia) for c in casos]
    assert cv1.metricas_oof == calcular_metricas(reales, cv1.predichos_oof)


def test_cv_oof_ajusta_umbral_sin_ver_el_fold_validado() -> None:
    casos = [
        _caso_frag("P001", "respondible", True),
        _caso_frag("P002", "respondible", True),
        _caso_frag("P079", "pedido_accion", False),
        _caso_frag("P080", "pedido_accion", False),
    ]
    umbrales = generar_umbrales(0.05, 0.95, 0.05)
    folds = comp.asignar_folds_agrupados(casos, {}, k_folds=2, semilla=42)
    fold0 = set(folds[0])

    # En fold 1 (entrenamiento para evaluar fold 0), el óptimo separa 0.10 (evidencia) de 0.30 (falta):
    # primer umbral con exactitud balanceada 1.0 es 0.15.
    probs_a = [0.0] * 4
    probs_b = [0.0] * 4
    for idx, caso in enumerate(casos):
        if idx in fold0:
            # Valores del fold 0: A se clasifica perfecto con u=0.15; B se invierte adrede.
            probs_a[idx] = 0.05 if caso.espera_evidencia else 0.40
            probs_b[idx] = 0.90 if caso.espera_evidencia else 0.05
        else:
            probs_a[idx] = 0.10 if caso.espera_evidencia else 0.30
            probs_b[idx] = 0.10 if caso.espera_evidencia else 0.30

    cv_a = comp.validacion_cruzada_agrupada(
        casos, probs_a, umbrales, modo="probabilidad", pares_ruido={}, k_folds=2, semilla=42
    )
    cv_b = comp.validacion_cruzada_agrupada(
        casos, probs_b, umbrales, modo="probabilidad", pares_ruido={}, k_folds=2, semilla=42
    )

    # Cambiar las probabilidades del fold 0 no cambia el umbral elegido para evaluar fold 0.
    assert cv_a.umbrales_por_fold[0] == pytest.approx(0.15)
    assert cv_b.umbrales_por_fold[0] == pytest.approx(0.15)

    for idx in folds[0]:
        esperado_a = comp.nivel_desde_evidencia(casos[idx].espera_evidencia)
        esperado_b = 2 if casos[idx].espera_evidencia else 1
        assert cv_a.predichos_oof[idx] == esperado_a
        assert cv_b.predichos_oof[idx] == esperado_b


def test_metricas_umbral_fijo_0865() -> None:
    # Incluye un caso sin fragmentos (best_score=None -> score_seguro=-1.0 -> falta evidencia).
    scores_fijo = [
        comp.score_seguro(0.87),
        comp.score_seguro(0.8649),
        comp.score_seguro(None),
        comp.score_seguro(0.88),
    ]
    res_fijo = comp.evaluar_umbral_fijo("umbral_0865", [1, 1, 2, 2], scores_fijo, 0.865, modo="score")
    assert res_fijo.umbral == pytest.approx(0.865)
    assert res_fijo.predichos == (1, 2, 2, 1)
    assert res_fijo.metricas.matriz.tp == 1
    assert res_fijo.metricas.matriz.tn == 1
    assert res_fijo.metricas.matriz.fp == 1
    assert res_fijo.metricas.matriz.fn == 1
    assert res_fijo.metricas.recall_n2 == pytest.approx(0.5)
    assert res_fijo.metricas.precision_n2 == pytest.approx(0.5)
    assert res_fijo.metricas.exactitud_balanceada == pytest.approx(0.5)


# --- Tabla por categoría, tasa fuente_en_topk y guardado de CSV/JSONL ------------------------


def test_tabla_por_categoria_y_tasa_fuente_topk() -> None:
    casos = [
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

    filas = comp.calcular_tabla_por_categoria(casos, preds)
    assert [f.categoria for f in filas] == ["respondible", "pedido_accion", "sin_sentido", "repo_md"]

    por_cat = {f.categoria: f for f in filas}
    assert por_cat["respondible"].casos == 2
    assert por_cat["respondible"].aciertos == {"umbral_0865": 1, "laya": 2}
    assert por_cat["respondible"].porcentajes["umbral_0865"] == pytest.approx(50.0)
    assert por_cat["respondible"].porcentajes["laya"] == pytest.approx(100.0)
    assert por_cat["pedido_accion"].aciertos == {"umbral_0865": 0, "laya": 1}
    assert por_cat["sin_sentido"].aciertos == {"umbral_0865": 0, "laya": 0}
    assert por_cat["repo_md"].aciertos == {"umbral_0865": 2, "laya": 2}

    con_fuente, total_resp, pct = comp.calcular_tasa_fuente_topk(casos)
    assert (con_fuente, total_resp) == (2, 3)
    assert pct == pytest.approx(200.0 / 3.0)


def test_guardar_comparativa_csv_sin_texto_manuales(tmp_path: Path) -> None:
    casos = [
        _caso_frag("P001", "respondible", True, 0.90, True),
        _caso_frag("F028", "sin_sentido", False, 0.87, None),
    ]
    ruta_comp = tmp_path / "comparativa.csv"
    comp.guardar_comparativa_csv(
        ruta_comp,
        casos,
        {
            "umbral_0865": [1, 1],
            "laya": [2, 1],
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
            "id": "P001",
            "categoria": "respondible",
            "espera_evidencia": "true",
            "umbral_0865": "true",
            "laya": "false",
        },
        {
            "id": "F028",
            "categoria": "sin_sentido",
            "espera_evidencia": "false",
            "umbral_0865": "true",
            "laya": "true",
        },
    ]

    with pytest.raises(ValueError, match="predicciones"):
        comp.guardar_comparativa_csv(
            ruta_comp,
            casos,
            {"umbral_0865": [1], "laya": [1, 2]},
        )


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
            chunk_id=uuid4(),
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
