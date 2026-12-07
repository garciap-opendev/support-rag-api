"""Métricas de clasificación Nivel 1 / Nivel 2 y barrido de umbrales.

Funciones puras, sin dependencias de base de datos ni de Laya, reutilizables
en evaluación de búsqueda (M2-08), clasificador (M2-09) y spike de Laya (M2-11).

Convención de clases:
- Nivel 1 (clase negativa): la respuesta está en los manuales.
- Nivel 2 (clase positiva): hay que abrir un ticket.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
import random
from typing import Literal

NIVELES_VALIDOS = (1, 2)
ModoUmbral = Literal["score", "probabilidad"]


@dataclass(frozen=True)
class MatrizConfusion:
    """Matriz de confusión tomando Nivel 2 (ticket) como clase positiva."""

    tp: int  # real=2, pred=2
    tn: int  # real=1, pred=1
    fp: int  # real=1, pred=2 (falso ticket)
    fn: int  # real=2, pred=1 (ticket perdido)


@dataclass(frozen=True)
class MetricasClasificacion:
    """Resumen de métricas para clasificación binaria Nivel 1 vs Nivel 2."""

    total: int
    exactitud: float
    exactitud_balanceada: float
    precision_n2: float
    recall_n2: float
    f1_n2: float
    recall_n1: float
    matriz: MatrizConfusion
    trampas_aciertos: int
    trampas_total: int
    trampas_tasa: float


@dataclass(frozen=True)
class PuntoUmbral:
    """Resultado de evaluación para un umbral puntual."""

    umbral: float
    metricas: MetricasClasificacion


@dataclass(frozen=True)
class ResultadoBarrido:
    """Resultado de un barrido de umbrales: mejor punto y curva completa."""

    mejor: PuntoUmbral
    puntos: tuple[PuntoUmbral, ...]


@dataclass(frozen=True)
class ResultadoValidacionCruzada:
    """Evaluación out-of-fold estratificada para la selección de umbral."""

    k_folds: int
    semilla: int
    umbrales_por_fold: tuple[float, ...]
    metricas_oof: MetricasClasificacion


def _validar_nivel(valor: object, nombre: str, indice: int) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor not in NIVELES_VALIDOS:
        raise ValueError(f"{nombre}[{indice}] inválido ({valor!r}): se esperaba 1 o 2.")
    return valor


def _dividir_seguro(numerador: float, denominador: float) -> float:
    return numerador / denominador if denominador else 0.0


def calcular_metricas(
    reales: Sequence[int],
    predichos: Sequence[int],
    es_trampa: Sequence[bool] | None = None,
) -> MetricasClasificacion:
    """Calcula exactitud, exactitud balanceada, métricas de Nivel 2, matriz y trampas."""
    if not reales:
        raise ValueError("La secuencia de etiquetas reales no puede estar vacía.")
    if len(reales) != len(predichos):
        raise ValueError(
            f"reales ({len(reales)}) y predichos ({len(predichos)}) deben tener el mismo largo."
        )
    if es_trampa is not None and len(es_trampa) != len(reales):
        raise ValueError(
            f"es_trampa ({len(es_trampa)}) y reales ({len(reales)}) deben tener el mismo largo."
        )

    tp = tn = fp = fn = 0
    trampas_total = 0
    trampas_aciertos = 0

    for indice, (real_raw, pred_raw) in enumerate(zip(reales, predichos)):
        real = _validar_nivel(real_raw, "reales", indice)
        pred = _validar_nivel(pred_raw, "predichos", indice)

        if real == 2 and pred == 2:
            tp += 1
        elif real == 1 and pred == 1:
            tn += 1
        elif real == 1 and pred == 2:
            fp += 1
        else:
            fn += 1

        if es_trampa is not None and es_trampa[indice]:
            trampas_total += 1
            if real == pred:
                trampas_aciertos += 1

    total = len(reales)
    exactitud = (tp + tn) / total
    recall_n2 = _dividir_seguro(tp, tp + fn)
    recall_n1 = _dividir_seguro(tn, tn + fp)

    if (tp + fn) > 0 and (tn + fp) > 0:
        exactitud_balanceada = 0.5 * (recall_n1 + recall_n2)
    elif (tp + fn) > 0:
        exactitud_balanceada = recall_n2
    else:
        exactitud_balanceada = recall_n1

    precision_n2 = _dividir_seguro(tp, tp + fp)
    f1_n2 = _dividir_seguro(2 * precision_n2 * recall_n2, precision_n2 + recall_n2)
    trampas_tasa = _dividir_seguro(trampas_aciertos, trampas_total)

    return MetricasClasificacion(
        total=total,
        exactitud=exactitud,
        exactitud_balanceada=exactitud_balanceada,
        precision_n2=precision_n2,
        recall_n2=recall_n2,
        f1_n2=f1_n2,
        recall_n1=recall_n1,
        matriz=MatrizConfusion(tp=tp, tn=tn, fp=fp, fn=fn),
        trampas_aciertos=trampas_aciertos,
        trampas_total=trampas_total,
        trampas_tasa=trampas_tasa,
    )


def generar_umbrales(inicio: float, fin: float, paso: float) -> list[float]:
    """Genera una lista inclusiva de umbrales usando Decimal para evitar deriva flotante."""
    d_inicio = Decimal(str(inicio))
    d_fin = Decimal(str(fin))
    d_paso = Decimal(str(paso))
    if d_paso <= 0:
        raise ValueError("El paso debe ser mayor que 0.")
    if d_inicio > d_fin:
        raise ValueError("El inicio no puede ser mayor que el fin.")

    umbrales: list[float] = []
    actual = d_inicio
    while actual <= d_fin:
        umbrales.append(float(actual))
        actual += d_paso
    return umbrales


def clasificar_por_score(scores: Sequence[float], umbral: float) -> list[int]:
    """Clasifica por score de similitud: Nivel 2 si score < umbral, Nivel 1 si score >= umbral."""
    return [2 if score < umbral else 1 for score in scores]


def clasificar_por_probabilidad(probabilidades_n2: Sequence[float], umbral: float) -> list[int]:
    """Clasifica por probabilidad de Nivel 2 (ticket): Nivel 2 si prob >= umbral."""
    return [2 if prob >= umbral else 1 for prob in probabilidades_n2]


def _clasificar(valores: Sequence[float], umbral: float, modo: ModoUmbral) -> list[int]:
    if modo == "score":
        return clasificar_por_score(valores, umbral)
    if modo == "probabilidad":
        return clasificar_por_probabilidad(valores, umbral)
    raise ValueError(f"Modo de umbral no soportado: {modo!r}. Use 'score' o 'probabilidad'.")


def _clave_orden_punto(punto: PuntoUmbral) -> tuple[float, float, float, float]:
    m = punto.metricas
    return (m.exactitud_balanceada, m.f1_n2, m.recall_n2, m.exactitud)


def barrer_umbrales(
    reales: Sequence[int],
    valores: Sequence[float],
    umbrales: Sequence[float],
    *,
    modo: ModoUmbral = "score",
    es_trampa: Sequence[bool] | None = None,
) -> ResultadoBarrido:
    """Evalúa todos los umbrales y devuelve el mejor según exactitud balanceada.

    En caso de empate en exactitud balanceada desempata por F1 de Nivel 2,
    recall de Nivel 2 y exactitud global.
    """
    if not umbrales:
        raise ValueError("La lista de umbrales no puede estar vacía.")
    if len(reales) != len(valores):
        raise ValueError(
            f"reales ({len(reales)}) y valores ({len(valores)}) deben tener el mismo largo."
        )

    puntos: list[PuntoUmbral] = []
    for umbral in umbrales:
        predichos = _clasificar(valores, umbral, modo)
        metricas = calcular_metricas(reales, predichos, es_trampa=es_trampa)
        puntos.append(PuntoUmbral(umbral=umbral, metricas=metricas))

    mejor = max(puntos, key=_clave_orden_punto)
    return ResultadoBarrido(mejor=mejor, puntos=tuple(puntos))


def validacion_cruzada_umbral(
    reales: Sequence[int],
    valores: Sequence[float],
    umbrales: Sequence[float],
    *,
    modo: ModoUmbral = "score",
    es_trampa: Sequence[bool] | None = None,
    k_folds: int = 5,
    semilla: int = 42,
) -> ResultadoValidacionCruzada:
    """Validación cruzada estratificada de k folds para estimar el desempeño out-of-fold.

    En cada fold ajusta el mejor umbral solo sobre el subconjunto de entrenamiento
    y predice el fold de validación con ese umbral.
    """
    if isinstance(k_folds, bool) or not isinstance(k_folds, int) or k_folds < 2:
        raise ValueError("k_folds debe ser un entero mayor o igual a 2.")
    if len(reales) != len(valores):
        raise ValueError(
            f"reales ({len(reales)}) y valores ({len(valores)}) deben tener el mismo largo."
        )
    if es_trampa is not None and len(es_trampa) != len(reales):
        raise ValueError(
            f"es_trampa ({len(es_trampa)}) y reales ({len(reales)}) deben tener el mismo largo."
        )
    if not umbrales:
        raise ValueError("La lista de umbrales no puede estar vacía.")

    indices_n1: list[int] = []
    indices_n2: list[int] = []
    for indice, nivel_raw in enumerate(reales):
        nivel = _validar_nivel(nivel_raw, "reales", indice)
        if nivel == 1:
            indices_n1.append(indice)
        else:
            indices_n2.append(indice)

    if len(indices_n1) < k_folds or len(indices_n2) < k_folds:
        raise ValueError(
            f"Se necesitan al menos {k_folds} ejemplos por clase para {k_folds} folds "
            f"(hay {len(indices_n1)} de Nivel 1 y {len(indices_n2)} de Nivel 2)."
        )

    rng = random.Random(semilla)
    rng.shuffle(indices_n1)
    rng.shuffle(indices_n2)

    folds: list[list[int]] = [[] for _ in range(k_folds)]
    for pos, idx in enumerate(indices_n1):
        folds[pos % k_folds].append(idx)
    for pos, idx in enumerate(indices_n2):
        folds[pos % k_folds].append(idx)

    predichos_oof = [0] * len(reales)
    umbrales_fold: list[float] = []

    for fold_val in range(k_folds):
        val_set = set(folds[fold_val])
        train_idx = [i for i in range(len(reales)) if i not in val_set]
        val_idx = sorted(val_set)

        train_reales = [reales[i] for i in train_idx]
        train_valores = [valores[i] for i in train_idx]
        barrido = barrer_umbrales(train_reales, train_valores, umbrales, modo=modo)
        umbral_elegido = barrido.mejor.umbral
        umbrales_fold.append(umbral_elegido)

        val_valores = [valores[i] for i in val_idx]
        val_preds = _clasificar(val_valores, umbral_elegido, modo)
        for idx, pred in zip(val_idx, val_preds):
            predichos_oof[idx] = pred

    metricas_oof = calcular_metricas(reales, predichos_oof, es_trampa=es_trampa)
    return ResultadoValidacionCruzada(
        k_folds=k_folds,
        semilla=semilla,
        umbrales_por_fold=tuple(umbrales_fold),
        metricas_oof=metricas_oof,
    )
