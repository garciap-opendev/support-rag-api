"""Tests unitarios de selección de evidencia para el MVP3 y su configuración (MS1)."""

from dataclasses import FrozenInstanceError
import logging
from uuid import UUID, uuid4

from pydantic import ValidationError
import pytest

from app.config import Settings, settings
from app.services.busqueda import ResultadoBusqueda
from app.services.seleccion_evidencia import (
    SeleccionEvidencia,
    normalizar_texto_fragmento,
    seleccionar_evidencia,
    seleccionar_evidencia_con_config,
)

_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_TEST = "test-only-jwt-secret-key-with-at-least-32-bytes"


def _crear_settings(**kwargs: object) -> Settings:
    """Instancia Settings sin leer `.env`, con los valores mínimos obligatorios."""
    return Settings(
        _env_file=None,
        database_url=_DATABASE_URL_TEST,
        jwt_secret=_SECRETO_TEST,
        **kwargs,
    )


def _fragmento(
    texto: str,
    score: float,
    *,
    filename: str = "manual.pdf",
    source: str = "upload",
    repo: str | None = None,
    path: str | None = None,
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
        pagina=1,
        chunk_index=chunk_index,
        chunk_id=chunk_id or uuid4(),
    )


def _verificar_invariante(
    entrada: list[ResultadoBusqueda],
    resultado: SeleccionEvidencia,
) -> None:
    total_contado = (
        len(resultado.evidencia)
        + resultado.descartados_duplicado
        + resultado.descartados_score
        + resultado.descartados_tope
    )
    assert total_contado == len(entrada)


# --- Servicio seleccionar_evidencia ------------------------------------------------------


def test_lista_vacia_devuelve_evidencia_vacia_y_contadores_en_cero() -> None:
    """Sin fragmentos de entrada devuelve evidencia vacía y todo en 0."""
    res = seleccionar_evidencia(
        [],
        score_minimo=0.84,
        max_fragmentos=20,
        max_caracteres=0,
    )

    assert res == SeleccionEvidencia(
        evidencia=[],
        descartados_duplicado=0,
        descartados_score=0,
        descartados_tope=0,
    )
    _verificar_invariante([], res)


def test_seleccion_evidencia_es_inmutable() -> None:
    """SeleccionEvidencia es un dataclass congelado (frozen=True)."""
    res = seleccionar_evidencia(
        [_fragmento("Texto único.", 0.90)],
        score_minimo=0.84,
        max_fragmentos=20,
        max_caracteres=0,
    )

    with pytest.raises(FrozenInstanceError):
        res.descartados_score = 1  # type: ignore[misc]


def test_duplicados_exactos_y_casi_exactos_en_documentos_distintos_conserva_mayor_score() -> None:
    """Duplicados con diferencias de mayúsculas/espacios/saltos entre upload y repo dejan el de mayor score."""
    manual = _fragmento(
        "Para registrar un débito ingrese a la pestaña Débitos.",
        0.91,
        filename="Manual_OMINT_Auditor.pdf",
        source="upload",
    )
    copia_repo = _fragmento(
        "  para   REGISTRAR un débito\ningrese\ta la pestaña débitos.  ",
        0.88,
        filename="copia-de-auditor.md",
        source="github",
        repo="org/docs",
        path="docs/copia-de-auditor.md",
    )
    exacto_menor = _fragmento(
        "Para registrar un débito ingrese a la pestaña Débitos.",
        0.86,
        filename="otro.pdf",
        source="upload",
    )
    # Se pasan desordenados para confirmar que siempre queda el de mayor score.
    entrada = [copia_repo, exacto_menor, manual]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.84,
        max_fragmentos=20,
        max_caracteres=0,
    )

    assert res.evidencia == [manual]
    assert res.descartados_duplicado == 2
    assert res.descartados_score == 0
    assert res.descartados_tope == 0
    _verificar_invariante(entrada, res)


def test_textos_parecidos_pero_distintos_no_son_duplicados() -> None:
    """Textos similares con palabras o puntuación distinta no se deduplican."""
    a = _fragmento("Para registrar un débito ingrese a Débitos.", 0.92)
    b = _fragmento("Para registrar un débito ingrese a la pestaña Débitos.", 0.90)
    c = _fragmento("Para anular un débito ingrese a Débitos.", 0.88)
    entrada = [a, b, c]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.84,
        max_fragmentos=20,
        max_caracteres=0,
    )

    assert res.evidencia == [a, b, c]
    assert res.descartados_duplicado == 0
    assert res.descartados_score == 0
    assert res.descartados_tope == 0
    _verificar_invariante(entrada, res)


def test_normalizar_texto_fragmento_colapsa_espacios_saltos_y_minusculas() -> None:
    """Normalizar pasa a minúsculas, une espacios/saltos en uno y quita bordes."""
    assert normalizar_texto_fragmento("  Hola\n\tMUNDO   2026 \r\n ") == "hola mundo 2026"


def test_score_minimo_borde_inclusivo_y_descarte_apenas_debajo() -> None:
    """Justo en score_minimo entra; apenas debajo sale."""
    arriba = _fragmento("Fragmento alto", 0.90)
    justo = _fragmento("Fragmento justo en el mínimo", 0.84)
    debajo = _fragmento("Fragmento apenas debajo", 0.8399)
    entrada = [arriba, justo, debajo]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.84,
        max_fragmentos=20,
        max_caracteres=0,
    )

    assert res.evidencia == [arriba, justo]
    assert res.descartados_duplicado == 0
    assert res.descartados_score == 1
    assert res.descartados_tope == 0
    _verificar_invariante(entrada, res)


def test_score_minimo_cero_no_descarta_nada_por_score() -> None:
    """Con score_minimo=0 no se descarta ningún fragmento por score (incluso negativos)."""
    a = _fragmento("Primero", 0.50)
    b = _fragmento("Cero", 0.0)
    c = _fragmento("Negativo de fake embeddings", -0.25)
    entrada = [a, b, c]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.0,
        max_fragmentos=20,
        max_caracteres=0,
    )

    assert res.evidencia == [a, b, c]
    assert res.descartados_score == 0
    _verificar_invariante(entrada, res)


def test_tope_de_cantidad_recorta_al_maximo() -> None:
    """Con 8 válidos y max_fragmentos=5 entran los 5 mejores y se descartan 3 por tope."""
    entrada = [_fragmento(f"Fragmento único {i}", 0.99 - i * 0.01) for i in range(8)]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.84,
        max_fragmentos=5,
        max_caracteres=0,
    )

    assert res.evidencia == entrada[:5]
    assert res.descartados_duplicado == 0
    assert res.descartados_score == 0
    assert res.descartados_tope == 3
    _verificar_invariante(entrada, res)


def test_tope_caracteres_cero_no_descarta_por_tamano() -> None:
    """Con max_caracteres=0 no se aplica recorte por longitud."""
    a = _fragmento("A" * 5000, 0.95)
    b = _fragmento("B" * 5000, 0.90)
    entrada = [a, b]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.84,
        max_fragmentos=20,
        max_caracteres=0,
    )

    assert res.evidencia == [a, b]
    assert res.descartados_tope == 0
    _verificar_invariante(entrada, res)


def test_tope_caracteres_primero_entra_siempre_aunque_supere_maximo() -> None:
    """El primer fragmento entra siempre aunque solo supere max_caracteres."""
    primero_largo = _fragmento("X" * 120, 0.95)
    segundo_corto = _fragmento("Y" * 10, 0.90)
    entrada = [primero_largo, segundo_corto]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.84,
        max_fragmentos=20,
        max_caracteres=50,
    )

    assert res.evidencia == [primero_largo]
    assert res.descartados_duplicado == 0
    assert res.descartados_score == 0
    assert res.descartados_tope == 1
    _verificar_invariante(entrada, res)


def test_tope_caracteres_saltea_uno_del_medio_y_acepta_uno_mas_corto_despues() -> None:
    """Si un fragmento intermedio no entra en el cupo restante, se saltea y se prueba el siguiente."""
    f1 = _fragmento("A" * 30, 0.95)  # acumulado: 30
    f2 = _fragmento("B" * 40, 0.92)  # 30 + 40 = 70 > 50 -> se saltea
    f3 = _fragmento("C" * 20, 0.89)  # 30 + 20 = 50 <= 50 -> entra
    f4 = _fragmento("D" * 1, 0.87)   # 50 + 1 = 51 > 50 -> se saltea
    entrada = [f1, f2, f3, f4]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.84,
        max_fragmentos=20,
        max_caracteres=50,
    )

    assert res.evidencia == [f1, f3]
    assert res.descartados_duplicado == 0
    assert res.descartados_score == 0
    assert res.descartados_tope == 2
    _verificar_invariante(entrada, res)


def test_entrada_desordenada_se_ordena_descendente_y_empates_mantienen_orden_original() -> None:
    """Ordena de mayor a menor score de forma estable preservando empates."""
    empate_1 = _fragmento("Primero en empate", 0.90, chunk_index=1)
    bajo = _fragmento("Más bajo", 0.85, chunk_index=2)
    mayor = _fragmento("El más alto", 0.96, chunk_index=3)
    empate_2 = _fragmento("Segundo en empate", 0.90, chunk_index=4)
    empate_3 = _fragmento("Tercero en empate", 0.90, chunk_index=5)
    entrada = [empate_1, bajo, mayor, empate_2, empate_3]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.84,
        max_fragmentos=20,
        max_caracteres=0,
    )

    assert res.evidencia == [mayor, empate_1, empate_2, empate_3, bajo]
    _verificar_invariante(entrada, res)


def test_orden_de_filtros_combinados_e_invariante() -> None:
    """Verifica el orden duplicados -> score -> cantidad -> caracteres y la suma exacta."""
    f_top = _fragmento("Alpha texto", 0.95)                  # entra (11 chars)
    f_dup_bajo = _fragmento("  alpha   texto\n", 0.70)       # duplicado (no cuenta como score)
    f_largo = _fragmento("B" * 40, 0.91)                     # pasa cantidad, sale por caracteres
    f_corto = _fragmento("Gamma", 0.88)                      # entra (11 + 5 = 16 <= 20)
    f_por_cantidad = _fragmento("Delta", 0.86)               # sale por max_fragmentos=3
    f_bajo = _fragmento("Epsilon bajo", 0.75)                # sale por score_minimo=0.84
    entrada = [f_bajo, f_dup_bajo, f_corto, f_top, f_por_cantidad, f_largo]

    res = seleccionar_evidencia(
        entrada,
        score_minimo=0.84,
        max_fragmentos=3,
        max_caracteres=20,
    )

    assert res.evidencia == [f_top, f_corto]
    assert res.descartados_duplicado == 1
    assert res.descartados_score == 1
    assert res.descartados_tope == 2  # f_por_cantidad (cantidad) + f_largo (caracteres)
    _verificar_invariante(entrada, res)


def test_seleccionar_evidencia_con_config_lee_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`seleccionar_evidencia_con_config` aplica los valores activos en `settings`."""
    monkeypatch.setattr(settings, "evidencia_score_minimo", 0.88)
    monkeypatch.setattr(settings, "evidencia_max_fragmentos", 1)
    monkeypatch.setattr(settings, "evidencia_max_caracteres", 0)
    entrada = [
        _fragmento("Uno", 0.95),
        _fragmento("Dos", 0.90),
        _fragmento("Tres", 0.85),
    ]

    res = seleccionar_evidencia_con_config(entrada)

    assert [item.fragmento for item in res.evidencia] == ["Uno"]
    assert res.descartados_duplicado == 0
    assert res.descartados_score == 1
    assert res.descartados_tope == 1
    _verificar_invariante(entrada, res)


@pytest.mark.parametrize(
    ("kwargs", "campo"),
    [
        ({"score_minimo": -0.1, "max_fragmentos": 5, "max_caracteres": 0}, "score_minimo"),
        ({"score_minimo": 1.1, "max_fragmentos": 5, "max_caracteres": 0}, "score_minimo"),
        ({"score_minimo": float("nan"), "max_fragmentos": 5, "max_caracteres": 0}, "score_minimo"),
        ({"score_minimo": True, "max_fragmentos": 5, "max_caracteres": 0}, "score_minimo"),
        ({"score_minimo": 0.5, "max_fragmentos": 0, "max_caracteres": 0}, "max_fragmentos"),
        ({"score_minimo": 0.5, "max_fragmentos": False, "max_caracteres": 0}, "max_fragmentos"),
        ({"score_minimo": 0.5, "max_fragmentos": 5, "max_caracteres": -1}, "max_caracteres"),
        ({"score_minimo": 0.5, "max_fragmentos": 5, "max_caracteres": True}, "max_caracteres"),
    ],
)
def test_seleccionar_evidencia_rechaza_parametros_invalidos(
    kwargs: dict[str, object],
    campo: str,
) -> None:
    """Parámetros fuera de rango o booleanos lanzan ValueError claro."""
    with pytest.raises(ValueError, match=campo):
        seleccionar_evidencia([], **kwargs)  # type: ignore[arg-type]


# --- Configuración (Settings) ------------------------------------------------------------


def test_config_seleccion_evidencia_defaults_sin_warning(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sin variables de entorno usa 0.84 / 20 / 0 y no emite WARNING (0.84 < 0.865)."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_TEST)
    monkeypatch.delenv("UMBRAL_EVIDENCIA", raising=False)
    monkeypatch.delenv("EVIDENCIA_SCORE_MINIMO", raising=False)
    monkeypatch.delenv("EVIDENCIA_MAX_FRAGMENTOS", raising=False)
    monkeypatch.delenv("EVIDENCIA_MAX_CARACTERES", raising=False)

    with caplog.at_level(logging.WARNING, logger="app.config"):
        cfg = Settings(_env_file=None)

    assert cfg.evidencia_score_minimo == 0.84
    assert cfg.evidencia_max_fragmentos == 20
    assert cfg.evidencia_max_caracteres == 0
    assert [r for r in caplog.records if r.name == "app.config"] == []


@pytest.mark.parametrize(
    ("env_vars", "esperado"),
    [
        (
            {
                "EVIDENCIA_SCORE_MINIMO": "0",
                "EVIDENCIA_MAX_FRAGMENTOS": "1",
                "EVIDENCIA_MAX_CARACTERES": "0",
            },
            (0.0, 1, 0),
        ),
        (
            {
                "EVIDENCIA_SCORE_MINIMO": "1",
                "EVIDENCIA_MAX_FRAGMENTOS": "20",
                "EVIDENCIA_MAX_CARACTERES": "500",
            },
            (1.0, 20, 500),
        ),
        (
            {
                "EVIDENCIA_SCORE_MINIMO": "0.85",
                "EVIDENCIA_MAX_FRAGMENTOS": "8",
                "EVIDENCIA_MAX_CARACTERES": "4000",
            },
            (0.85, 8, 4000),
        ),
    ],
)
def test_config_seleccion_evidencia_valores_validos_desde_env(
    monkeypatch: pytest.MonkeyPatch,
    env_vars: dict[str, str],
    esperado: tuple[float, int, int],
) -> None:
    """Acepta valores válidos incluyendo los extremos de cada variable."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_TEST)
    for clave, valor in env_vars.items():
        monkeypatch.setenv(clave, valor)

    cfg = Settings(_env_file=None)

    assert (
        cfg.evidencia_score_minimo,
        cfg.evidencia_max_fragmentos,
        cfg.evidencia_max_caracteres,
    ) == esperado


@pytest.mark.parametrize("valor", [-0.01, -1, 1.01, 2.0])
def test_config_evidencia_score_minimo_invalido_falla(valor: float) -> None:
    """Rechaza EVIDENCIA_SCORE_MINIMO fuera de [0, 1]."""
    with pytest.raises(ValidationError, match="evidencia_score_minimo"):
        _crear_settings(evidencia_score_minimo=valor)


@pytest.mark.parametrize("valor", [0, -1, 21, 100])
def test_config_evidencia_max_fragmentos_invalido_falla(valor: int) -> None:
    """Rechaza EVIDENCIA_MAX_FRAGMENTOS fuera de [1, 20]."""
    with pytest.raises(ValidationError, match="evidencia_max_fragmentos"):
        _crear_settings(evidencia_max_fragmentos=valor)


@pytest.mark.parametrize("valor", [-1, 1, 100, 499])
def test_config_evidencia_max_caracteres_invalido_falla(valor: int) -> None:
    """Rechaza EVIDENCIA_MAX_CARACTERES negativo o entre 1 y 499."""
    with pytest.raises(ValidationError, match="evidencia_max_caracteres"):
        _crear_settings(evidencia_max_caracteres=valor)


def test_config_warning_cuando_score_minimo_supera_umbral_evidencia(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Si EVIDENCIA_SCORE_MINIMO > UMBRAL_EVIDENCIA emite WARNING con ambos valores sin fallar."""
    with caplog.at_level(logging.WARNING, logger="app.config"):
        cfg = _crear_settings(umbral_evidencia=0.865, evidencia_score_minimo=0.9)

    assert cfg.evidencia_score_minimo == 0.9
    assert cfg.umbral_evidencia == 0.865
    warnings = [
        r for r in caplog.records if r.name == "app.config" and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    mensaje = warnings[0].getMessage()
    assert "0.9" in mensaje
    assert "0.865" in mensaje
    assert "evidence puede quedar vacía aunque haya evidencia suficiente" in mensaje


def test_config_sin_warning_cuando_score_minimo_igual_a_umbral(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Si EVIDENCIA_SCORE_MINIMO == UMBRAL_EVIDENCIA no emite WARNING."""
    with caplog.at_level(logging.WARNING, logger="app.config"):
        _crear_settings(umbral_evidencia=0.865, evidencia_score_minimo=0.865)

    assert [r for r in caplog.records if r.name == "app.config"] == []
