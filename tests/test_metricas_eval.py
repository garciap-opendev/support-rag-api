"""Tests unitarios puros para eval/metricas.py.

No requiere Laya, base de datos ni archivos de resultados.
"""

import pytest

from eval.metricas import (
    MatrizConfusion,
    barrer_umbrales,
    calcular_metricas,
    clasificar_por_probabilidad,
    clasificar_por_score,
    generar_umbrales,
    validacion_cruzada_umbral,
)


def test_metricas_clasificacion_perfecta() -> None:
    reales = [1, 1, 1, 1, 2, 2, 2]
    predichos = [1, 1, 1, 1, 2, 2, 2]

    m = calcular_metricas(reales, predichos)

    assert m.total == 7
    assert m.exactitud == pytest.approx(1.0)
    assert m.exactitud_balanceada == pytest.approx(1.0)
    assert m.precision_n2 == pytest.approx(1.0)
    assert m.recall_n2 == pytest.approx(1.0)
    assert m.f1_n2 == pytest.approx(1.0)
    assert m.recall_n1 == pytest.approx(1.0)
    assert m.matriz == MatrizConfusion(tp=3, tn=4, fp=0, fn=0)
    assert m.trampas_total == 0
    assert m.trampas_aciertos == 0
    assert m.trampas_tasa == pytest.approx(0.0)


def test_metricas_caso_mixto_y_exactitud_balanceada() -> None:
    # 6 reales Nivel 1 (4 TN, 2 FP) y 4 reales Nivel 2 (3 TP, 1 FN)
    reales = [1, 1, 1, 1, 1, 1, 2, 2, 2, 2]
    predichos = [1, 1, 1, 1, 2, 2, 2, 2, 2, 1]

    m = calcular_metricas(reales, predichos)

    assert m.matriz == MatrizConfusion(tp=3, tn=4, fp=2, fn=1)
    assert m.exactitud == pytest.approx(7 / 10)
    assert m.recall_n1 == pytest.approx(4 / 6)
    assert m.recall_n2 == pytest.approx(3 / 4)
    assert m.exactitud_balanceada == pytest.approx(0.5 * (4 / 6 + 3 / 4))
    assert m.precision_n2 == pytest.approx(3 / 5)
    assert m.f1_n2 == pytest.approx(2 * (3 / 5) * (3 / 4) / ((3 / 5) + (3 / 4)))


def test_metricas_todo_nivel1_sin_division_por_cero() -> None:
    reales = [1, 1, 2, 2]
    predichos = [1, 1, 1, 1]

    m = calcular_metricas(reales, predichos)

    assert m.matriz == MatrizConfusion(tp=0, tn=2, fp=0, fn=2)
    assert m.exactitud == pytest.approx(0.5)
    assert m.exactitud_balanceada == pytest.approx(0.5)
    assert m.precision_n2 == pytest.approx(0.0)
    assert m.recall_n2 == pytest.approx(0.0)
    assert m.f1_n2 == pytest.approx(0.0)


def test_metricas_aciertos_en_trampas() -> None:
    reales = [1, 2, 2, 2, 1]
    predichos = [1, 2, 1, 2, 2]
    trampas = [False, True, True, True, False]

    m = calcular_metricas(reales, predichos, es_trampa=trampas)

    assert m.trampas_total == 3
    assert m.trampas_aciertos == 2
    assert m.trampas_tasa == pytest.approx(2 / 3)


@pytest.mark.parametrize(
    ("reales", "predichos", "trampas"),
    [
        ([], [], None),
        ([1, 2], [1], None),
        ([1, 2], [1, 2], [True]),
        ([1, 3], [1, 2], None),
        ([1, 2], [1, 0], None),
        ([True, 2], [1, 2], None),
    ],
    ids=[
        "vacio",
        "largo-predichos",
        "largo-trampas",
        "real-invalido",
        "predicho-invalido",
        "booleano-como-nivel",
    ],
)
def test_metricas_valida_largos_y_niveles_invalidos(
    reales: list, predichos: list, trampas: list | None
) -> None:
    with pytest.raises(ValueError):
        calcular_metricas(reales, predichos, es_trampa=trampas)


def test_clasificar_por_score_umbral_y_frontera() -> None:
    scores = [0.79, 0.85, 0.8501, 0.91]

    assert clasificar_por_score(scores, umbral=0.85) == [2, 1, 1, 1]


def test_clasificar_por_probabilidad_ticket_y_frontera() -> None:
    probs = [0.10, 0.499, 0.50, 0.85]

    assert clasificar_por_probabilidad(probs, umbral=0.50) == [1, 1, 2, 2]


def test_barrido_umbrales_por_score_elige_mejor_exactitud_balanceada() -> None:
    reales = [1, 1, 1, 2, 2, 2]
    scores = [0.92, 0.88, 0.86, 0.82, 0.79, 0.75]
    trampas = [False, False, False, True, False, False]
    umbrales = [0.80, 0.84, 0.90]

    resultado = barrer_umbrales(reales, scores, umbrales, modo="score", es_trampa=trampas)

    assert len(resultado.puntos) == 3
    assert resultado.mejor.umbral == pytest.approx(0.84)
    assert resultado.mejor.metricas.exactitud_balanceada == pytest.approx(1.0)
    assert resultado.mejor.metricas.trampas_aciertos == 1
    assert resultado.mejor.metricas.trampas_total == 1


def test_barrido_umbrales_por_probabilidad_ticket() -> None:
    reales = [1, 1, 1, 2, 2, 2]
    probs_ticket = [0.10, 0.25, 0.35, 0.45, 0.70, 0.90]
    umbrales = [0.20, 0.40, 0.60]

    resultado = barrer_umbrales(reales, probs_ticket, umbrales, modo="probabilidad")

    assert resultado.mejor.umbral == pytest.approx(0.40)
    assert resultado.mejor.metricas.exactitud_balanceada == pytest.approx(1.0)
    assert resultado.mejor.metricas.f1_n2 == pytest.approx(1.0)


def test_generar_umbrales_rango_y_paso() -> None:
    umbrales = generar_umbrales(0.78, 0.92, 0.005)

    assert len(umbrales) == 29
    assert umbrales[0] == 0.78
    assert umbrales[1] == 0.785
    assert umbrales[-1] == 0.92

    with pytest.raises(ValueError):
        generar_umbrales(0.90, 0.80, 0.01)
    with pytest.raises(ValueError):
        generar_umbrales(0.80, 0.90, 0.0)


def test_validacion_cruzada_umbral_estratificada_y_reproducible() -> None:
    # 10 de Nivel 1 (scores altos) y 10 de Nivel 2 (scores bajos), separables en 0.85
    reales = [1] * 10 + [2] * 10
    scores = [0.87 + i * 0.01 for i in range(10)] + [0.70 + i * 0.01 for i in range(10)]
    trampas = [False] * 18 + [True, True]
    umbrales = [0.75, 0.85, 0.95]

    cv1 = validacion_cruzada_umbral(
        reales, scores, umbrales, modo="score", es_trampa=trampas, k_folds=5, semilla=42
    )
    cv2 = validacion_cruzada_umbral(
        reales, scores, umbrales, modo="score", es_trampa=trampas, k_folds=5, semilla=42
    )

    assert cv1 == cv2
    assert cv1.k_folds == 5
    assert len(cv1.umbrales_por_fold) == 5
    assert all(u == pytest.approx(0.85) for u in cv1.umbrales_por_fold)
    assert cv1.metricas_oof.exactitud_balanceada == pytest.approx(1.0)
    assert cv1.metricas_oof.trampas_aciertos == 2
    assert cv1.metricas_oof.trampas_total == 2


def test_validacion_cruzada_requiere_minimo_por_clase() -> None:
    with pytest.raises(ValueError):
        validacion_cruzada_umbral([1, 1, 2], [0.9, 0.8, 0.7], [0.75], k_folds=3)
