"""Migraciones de Alembic: arranque (init_db), bases existentes sin Alembic y árbol de revisiones.

No usan Postgres: el inspector, la conexión y los comandos de Alembic están mockeados.
"""

from configparser import ConfigParser
import logging
from unittest.mock import MagicMock

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest

from app import database

TABLAS_INICIALES = ["clientes", "documents", "chunks"]
FK_CLIENTE = {"constrained_columns": ["client_id"], "referred_table": "clientes"}


def _inspector(
    tablas: list[str],
    columnas: dict[str, frozenset[str]] | None = None,
    fks_documents: list[dict] | None = None,
) -> MagicMock:
    """Inspector falso con las tablas, columnas y claves foráneas indicadas."""
    columnas = database.COLUMNAS_INICIALES if columnas is None else columnas
    inspector = MagicMock()
    inspector.get_table_names.return_value = tablas
    inspector.get_columns.side_effect = lambda tabla: [
        {"name": nombre} for nombre in columnas.get(tabla, ())
    ]
    inspector.get_foreign_keys.return_value = (
        [FK_CLIENTE] if fks_documents is None else fks_documents
    )
    return inspector


@pytest.fixture
def comandos(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Registra en orden los stamp/upgrade de Alembic en lugar de ejecutarlos."""
    llamadas: list[str] = []
    monkeypatch.setattr(
        database.command, "stamp", lambda _cfg, rev: llamadas.append(f"stamp {rev}")
    )
    monkeypatch.setattr(
        database.command, "upgrade", lambda _cfg, rev: llamadas.append(f"upgrade {rev}")
    )
    return llamadas


def _conexion(tipo_embedding: str | None = "vector(384)") -> MagicMock:
    conn = MagicMock()
    conn.execute.return_value.scalar.return_value = tipo_embedding
    return conn


def _usar_inspector(monkeypatch: pytest.MonkeyPatch, inspector: MagicMock) -> None:
    monkeypatch.setattr(database, "inspect", lambda _conn: inspector)


# --- Bases nuevas y existentes -----------------------------------------------------------


def test_base_nueva_solo_aplica_upgrade_head(
    monkeypatch: pytest.MonkeyPatch, comandos: list[str]
) -> None:
    _usar_inspector(monkeypatch, _inspector([]))

    database.aplicar_migraciones(_conexion())

    assert comandos == ["upgrade head"]


def test_base_existente_sin_alembic_hace_stamp_de_la_inicial(
    monkeypatch: pytest.MonkeyPatch,
    comandos: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Tablas de create_all sin alembic_version -> stamp 0001 (nunca head) y upgrade head."""
    _usar_inspector(monkeypatch, _inspector(TABLAS_INICIALES))

    with caplog.at_level(logging.WARNING, logger="app.database"):
        database.aplicar_migraciones(_conexion())

    assert comandos == ["stamp 0001", "upgrade head"]
    avisos = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(avisos) == 1
    assert "sin Alembic" in avisos[0].getMessage()
    assert "stamp 0001" in avisos[0].getMessage()


def test_base_con_alembic_version_no_hace_stamp(
    monkeypatch: pytest.MonkeyPatch, comandos: list[str]
) -> None:
    _usar_inspector(monkeypatch, _inspector([*TABLAS_INICIALES, "alembic_version"]))

    database.aplicar_migraciones(_conexion())

    assert comandos == ["upgrade head"]


def test_base_con_solo_algunas_tablas_falla_sin_tocar_nada(
    monkeypatch: pytest.MonkeyPatch, comandos: list[str]
) -> None:
    _usar_inspector(monkeypatch, _inspector(["documents", "chunks"]))

    with pytest.raises(database.EsquemaIncompatibleError, match="clientes"):
        database.aplicar_migraciones(_conexion())

    assert comandos == []


@pytest.mark.parametrize(
    ("inspector", "tipo_embedding", "mensaje"),
    [
        (
            _inspector(
                TABLAS_INICIALES,
                columnas={
                    **database.COLUMNAS_INICIALES,
                    "documents": database.COLUMNAS_INICIALES["documents"] - {"repo", "path"},
                },
            ),
            "vector(384)",
            "documents: faltan las columnas path, repo",
        ),
        (
            _inspector(TABLAS_INICIALES, fks_documents=[]),
            "vector(384)",
            "documents.client_id no tiene clave foránea a clientes.id",
        ),
        (
            _inspector(TABLAS_INICIALES),
            "vector(1536)",
            "chunks.embedding es vector(1536), se esperaba vector(384)",
        ),
    ],
    ids=["faltan-columnas", "sin-fk-a-clientes", "otra-dimension"],
)
def test_base_existente_que_no_coincide_con_la_inicial_falla(
    monkeypatch: pytest.MonkeyPatch,
    comandos: list[str],
    inspector: MagicMock,
    tipo_embedding: str,
    mensaje: str,
) -> None:
    """Si el esquema viejo no es el de 0001 no se hace stamp: error con lo que falta."""
    _usar_inspector(monkeypatch, inspector)

    with pytest.raises(database.EsquemaIncompatibleError) as error:
        database.aplicar_migraciones(_conexion(tipo_embedding))

    assert mensaje in str(error.value)
    assert comandos == []


# --- Árbol de migraciones y configuración ---------------------------------------------------


def test_una_sola_head_y_la_primera_es_0001() -> None:
    scripts = ScriptDirectory.from_config(Config(str(database.ALEMBIC_INI)))

    assert len(scripts.get_heads()) == 1
    assert scripts.get_bases() == [database.REVISION_INICIAL] == ["0001"]


def test_alembic_ini_no_tiene_la_url_de_la_base() -> None:
    """La URL sale de DATABASE_URL en env.py; nunca queda escrita en alembic.ini."""
    ini = ConfigParser(interpolation=None)
    ini.read(database.ALEMBIC_INI, encoding="utf-8")

    assert not ini.has_option("alembic", "sqlalchemy.url")
    assert "postgresql" not in database.ALEMBIC_INI.read_text(encoding="utf-8")
