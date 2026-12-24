"""Métricas de base de datos por request: consultas, tráfico en MB, MB/s y línea de log."""

from collections.abc import Generator
from datetime import datetime, timezone
from decimal import Decimal
import logging
import re
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.database import engine as engine_app
from app.database import get_db
from app.main import app
from app.metricas_db import (
    BYTES_POR_MB,
    DURACION_MINIMA_S,
    RUTA_DESCONOCIDA,
    MetricasRequest,
    _antes_de_ejecutar,
    _despues_de_ejecutar,
    bytes_a_mb,
    bytes_recibidos_del_cursor,
    calcular_mb_por_segundo,
    medir_request,
    metricas_actuales,
    registrar_listeners,
    tamano_parametros,
    tamano_valor,
)
from app.services.ingestion import IngestionResult

_PATRON_LINEA = re.compile(
    r"^Metricas DB metodo=(?P<metodo>\S+) ruta=(?P<ruta>\S+) status=(?P<status>\d{3}) "
    r"consultas=(?P<consultas>\d+) mb_enviados=(?P<mb_enviados>\d+\.\d{6}) "
    r"mb_recibidos=(?P<mb_recibidos>\d+\.\d{6}) mb_totales=(?P<mb_totales>\d+\.\d{6}) "
    r"mb_por_segundo=(?P<mb_por_segundo>\d+\.\d{6}) "
    r"duracion_ms=(?P<duracion_ms>\d+\.\d{2}) duracion_s=(?P<duracion_s>\d+\.\d{4})$"
)


# --- Tamaño de valores y parámetros ---------------------------------------------------


def test_tamano_valor_str_cuenta_bytes_utf8() -> None:
    assert tamano_valor("abc") == 3
    assert tamano_valor("canción") == 8  # la ó ocupa 2 bytes
    assert tamano_valor("ñandú") == 7
    assert tamano_valor("") == 0


def test_tamano_valor_bytes_none_y_bool() -> None:
    assert tamano_valor(b"\x00\x01\x02") == 3
    assert tamano_valor(bytearray(5)) == 5
    assert tamano_valor(memoryview(b"abcd")) == 4
    assert tamano_valor(None) == 0
    assert tamano_valor(True) == 1
    assert tamano_valor(False) == 1


def test_tamano_valor_numeros_como_texto() -> None:
    assert tamano_valor(7) == 1
    assert tamano_valor(-1234) == 5
    assert tamano_valor(0.5) == 3
    assert tamano_valor(Decimal("12.50")) == 5


def test_tamano_valor_uuid_y_fechas() -> None:
    assert tamano_valor(uuid4()) == 36
    momento = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert tamano_valor(momento) == len("2026-12-03T12:00:00+00:00")


def test_tamano_valor_vector_384_igual_al_texto_de_pgvector() -> None:
    vector = [0.0123456789 * (i % 7 - 3) for i in range(384)]
    texto_pgvector = Vector(384).bind_processor(None)(vector)

    assert tamano_valor(vector) == len(texto_pgvector)
    # Ya convertido por pgvector llega como str: mide lo mismo.
    assert tamano_valor(texto_pgvector) == len(texto_pgvector)


def test_tamano_valor_listas_mixtas_y_otros() -> None:
    assert tamano_valor([]) == 2  # "[]"
    assert tamano_valor(["ab", None, b"c"]) == 3
    assert tamano_valor({"a": 1}) == len('{"a": 1}')


def test_tamano_parametros_dict_tupla_y_executemany() -> None:
    assert tamano_parametros(None) == 0
    assert tamano_parametros({"id": 7, "nombre": "canción"}) == 1 + 8
    assert tamano_parametros((7, "canción")) == 1 + 8
    juegos = [{"id": 1, "nombre": "a"}, {"id": 2, "nombre": "bb"}, {"id": 3, "nombre": "ccc"}]
    assert tamano_parametros(juegos, executemany=True) == 3 + 6


def test_tamano_parametros_insertmanyvalues_dict_aplanado() -> None:
    """INSERT de varias filas en un solo VALUES: llega un dict con executemany=True."""
    vector = Vector(384).bind_processor(None)([0.1] * 384)
    aplanado = {
        "content__0": "uno",
        "embedding__0": vector,
        "content__1": "dos",
        "embedding__1": vector,
    }
    esperado = 3 + 3 + 2 * len(vector)
    assert tamano_parametros(aplanado, executemany=True) == esperado


# --- Bytes recibidos (psycopg) --------------------------------------------------------


class _PGResultFalso:
    """Imita `psycopg.pq.PGresult`: valores crudos por fila y columna."""

    def __init__(self, filas: list[list[bytes | None]]) -> None:
        self._filas = filas
        self.ntuples = len(filas)
        self.nfields = len(filas[0]) if filas else 0

    def get_value(self, fila: int, columna: int) -> bytes | None:
        return self._filas[fila][columna]


def test_bytes_recibidos_suma_los_valores_crudos() -> None:
    cursor = SimpleNamespace(
        pgresult=_PGResultFalso([[b"omint", b"OMINT", b"t"], [b"demo", None, b"f"]])
    )
    assert bytes_recibidos_del_cursor(cursor) == 5 + 5 + 1 + 4 + 0 + 1


def test_bytes_recibidos_sin_pgresult_da_cero() -> None:
    assert bytes_recibidos_del_cursor(object()) == 0  # otro driver (ej. sqlite3)
    assert bytes_recibidos_del_cursor(SimpleNamespace(pgresult=None)) == 0
    assert bytes_recibidos_del_cursor(SimpleNamespace(pgresult=_PGResultFalso([]))) == 0


def test_bytes_recibidos_si_falla_el_driver_da_cero() -> None:
    class _Roto:
        ntuples = 1
        nfields = 1

        def get_value(self, _fila: int, _columna: int) -> bytes:
            raise RuntimeError("resultado liberado")

    assert bytes_recibidos_del_cursor(SimpleNamespace(pgresult=_Roto())) == 0


def test_listener_despues_suma_los_bytes_recibidos() -> None:
    cursor = SimpleNamespace(pgresult=_PGResultFalso([[b"12345"]]))
    with medir_request() as metricas:
        _despues_de_ejecutar(None, cursor, "SELECT 1", None, None, False)
        _despues_de_ejecutar(None, cursor, "SELECT 1", None, None, False)
    assert metricas.bytes_recibidos == 10
    assert metricas.mb_recibidos == pytest.approx(10 / BYTES_POR_MB)


# --- Conversión a MB y cálculo de MB/s ------------------------------------------------


def test_bytes_a_mb_usa_criterio_binario_y_casos_borde() -> None:
    assert BYTES_POR_MB == 1_048_576
    assert bytes_a_mb(0) == 0.0
    assert bytes_a_mb(-100) == 0.0
    assert bytes_a_mb(float("nan")) == 0.0
    assert bytes_a_mb(float("inf")) == 0.0
    assert bytes_a_mb(BYTES_POR_MB) == pytest.approx(1.0)
    assert bytes_a_mb(BYTES_POR_MB // 2) == pytest.approx(0.5)
    assert bytes_a_mb(1) == pytest.approx(1 / BYTES_POR_MB)
    assert bytes_a_mb(46_428) == pytest.approx(46_428 / BYTES_POR_MB)


def test_calcular_mb_por_segundo_normal_y_casos_borde() -> None:
    assert calcular_mb_por_segundo(2.0, 0.5) == pytest.approx(4.0)
    assert calcular_mb_por_segundo(0.5, 0.25) == pytest.approx(2.0)
    assert calcular_mb_por_segundo(1 / BYTES_POR_MB, 0.001) == pytest.approx(
        (1 / BYTES_POR_MB) / 0.001
    )
    # Casos borde: duración cero, negativa, ínfima o volumen nulo/inválido.
    assert calcular_mb_por_segundo(1.0, 0.0) == 0.0
    assert calcular_mb_por_segundo(1.0, -0.5) == 0.0
    assert calcular_mb_por_segundo(1.0, DURACION_MINIMA_S / 10) == 0.0
    assert calcular_mb_por_segundo(0.0, 1.0) == 0.0
    assert calcular_mb_por_segundo(-1.0, 1.0) == 0.0
    assert calcular_mb_por_segundo(float("inf"), 1.0) == 0.0
    assert calcular_mb_por_segundo(1.0, float("nan")) == 0.0


def test_metricas_request_expone_mb_y_mb_por_segundo() -> None:
    metricas = MetricasRequest(
        consultas=3,
        bytes_enviados=BYTES_POR_MB,
        bytes_recibidos=BYTES_POR_MB // 2,
    )
    assert metricas.mb_enviados == pytest.approx(1.0)
    assert metricas.mb_recibidos == pytest.approx(0.5)
    assert metricas.mb_totales == pytest.approx(1.5)
    assert metricas.mb_por_segundo(0.5) == pytest.approx(3.0)
    assert metricas.mb_por_segundo(0.0) == 0.0


# --- Listeners sobre un engine real (SQLite en memoria) -------------------------------


@pytest.fixture
def engine_sqlite() -> Generator[Engine, None, None]:
    engine = create_engine("sqlite://")
    registrar_listeners(engine)
    registrar_listeners(engine)  # registrar dos veces no duplica los contadores
    with engine.connect():
        pass  # primera conexión fuera del contexto medido
    yield engine
    engine.dispose()


def test_sqlite_cuenta_consultas_y_bytes_enviados(engine_sqlite: Engine) -> None:
    with medir_request() as metricas, engine_sqlite.connect() as conn:
        conn.execute(text("SELECT 1"))
        conn.execute(text("CREATE TABLE t (id INTEGER, nombre TEXT)"))
        conn.execute(
            text("INSERT INTO t (id, nombre) VALUES (:id, :nombre)"),
            {"id": 7, "nombre": "canción"},
        )

    assert metricas.consultas == 3
    esperado = (
        len("SELECT 1")
        + len("CREATE TABLE t (id INTEGER, nombre TEXT)")
        + len("INSERT INTO t (id, nombre) VALUES (?, ?)")
        + 1  # 7
        + 8  # "canción" en UTF-8
    )
    assert metricas.bytes_enviados == esperado
    assert metricas.bytes_recibidos == 0  # sqlite3 no expone pgresult


def test_sqlite_executemany_cuenta_una_consulta_y_todos_los_parametros(
    engine_sqlite: Engine,
) -> None:
    with engine_sqlite.connect() as conn:
        conn.execute(text("CREATE TABLE t (id INTEGER, nombre TEXT)"))
        with medir_request() as metricas:
            conn.execute(
                text("INSERT INTO t (id, nombre) VALUES (:id, :nombre)"),
                [{"id": 1, "nombre": "a"}, {"id": 2, "nombre": "bb"}, {"id": 3, "nombre": "ccc"}],
            )

    assert metricas.consultas == 1
    assert metricas.bytes_enviados == len("INSERT INTO t (id, nombre) VALUES (?, ?)") + 3 + 6


def test_sin_contexto_no_se_cuenta_nada(engine_sqlite: Engine) -> None:
    assert metricas_actuales() is None
    with engine_sqlite.connect() as conn:
        conn.execute(text("SELECT 1"))
    assert metricas_actuales() is None


def test_el_engine_de_la_app_tiene_los_listeners() -> None:
    assert event.contains(engine_app, "before_cursor_execute", _antes_de_ejecutar)
    assert event.contains(engine_app, "after_cursor_execute", _despues_de_ejecutar)


def test_el_engine_de_la_app_tiene_pool_pre_ping() -> None:
    """Reconecta si la base cortó la conexión (por ejemplo, tras reiniciar Postgres)."""
    assert engine_app.pool._pre_ping is True


# --- Línea de log por request ---------------------------------------------------------


def _lineas_metricas(caplog: pytest.LogCaptureFixture) -> list[re.Match[str]]:
    lineas = [
        r.getMessage()
        for r in caplog.records
        if r.name == "app.metricas_db" and r.getMessage().startswith("Metricas DB ")
    ]
    coincidencias = [_PATRON_LINEA.match(linea) for linea in lineas]
    assert all(coincidencias), f"Línea con formato inesperado: {lineas}"
    return coincidencias  # type: ignore[return-value]


@pytest.fixture
def client_sqlite(engine_sqlite: Engine) -> Generator[TestClient, None, None]:
    """Cliente cuya sesión es SQLite real, para que se ejecute SQL de verdad."""
    sesiones = sessionmaker(bind=engine_sqlite)

    def _get_db() -> Generator[Session, None, None]:
        db = sesiones()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_post_emite_una_linea_sin_cliente_ni_archivo(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        "app.api.documents.ingest_pdf_document",
        lambda **_kwargs: IngestionResult(document_id=uuid4(), chunks_count=2, already_indexed=False),
    )

    with caplog.at_level(logging.INFO, logger="app.metricas_db"):
        respuesta = client.post(
            "/api/documents",
            headers=auth_headers("cliente-reservado-xyz"),
            files={"file": ("manual-privado.pdf", b"%PDF-1.4 texto", "application/pdf")},
        )

    assert respuesta.status_code == 201
    lineas = _lineas_metricas(caplog)
    assert len(lineas) == 1
    linea = lineas[0]
    assert linea["metodo"] == "POST"
    assert linea["ruta"] == "/api/documents"
    assert linea["status"] == "201"
    assert linea["consultas"] == "0"  # sesión simulada: no se ejecuta SQL
    assert linea["mb_enviados"] == "0.000000"
    assert linea["mb_recibidos"] == "0.000000"
    assert linea["mb_totales"] == "0.000000"
    assert linea["mb_por_segundo"] == "0.000000"
    mensaje = linea.string
    assert "cliente-reservado-xyz" not in mensaje
    assert "manual-privado" not in mensaje
    assert "clienteId" not in mensaje
    assert "bytes_enviados" not in mensaje
    assert "bytes_recibidos" not in mensaje


def test_delete_loguea_la_plantilla_sin_id_ni_query(
    client: TestClient, auth_headers, caplog: pytest.LogCaptureFixture
) -> None:
    document_id = uuid4()

    with caplog.at_level(logging.INFO, logger="app.metricas_db"):
        respuesta = client.delete(
            f"/api/documents/{document_id}", headers=auth_headers("omint")
        )

    assert respuesta.status_code == 204
    linea = _lineas_metricas(caplog)[0]
    assert linea["metodo"] == "DELETE"
    assert linea["ruta"] == "/api/documents/{document_id}"
    assert linea["status"] == "204"
    assert str(document_id) not in linea.string
    assert "omint" not in linea.string


def test_health_con_sqlite_cuenta_una_consulta(
    client_sqlite: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.metricas_db"):
        respuesta = client_sqlite.get("/health")

    assert respuesta.status_code == 200
    linea = _lineas_metricas(caplog)[0]
    esperado_mb = f"{len('SELECT 1') / BYTES_POR_MB:.6f}"
    assert linea["ruta"] == "/health"
    assert linea["status"] == "200"
    assert linea["consultas"] == "1"
    assert linea["mb_enviados"] == esperado_mb
    assert linea["mb_recibidos"] == "0.000000"
    assert linea["mb_totales"] == esperado_mb
    assert float(linea["mb_por_segundo"]) >= 0.0
    assert float(linea["duracion_ms"]) >= 0.0
    assert float(linea["duracion_s"]) >= 0.0


def test_middleware_loguea_mb_mb_por_segundo_y_tiempos_deterministas(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tiempos = iter([100.0, 100.5])  # 0.5 s = 500.00 ms
    monkeypatch.setattr("app.metricas_db.perf_counter", lambda: next(tiempos))

    class _SesionConTrafico:
        def execute(self, _stmt: object) -> None:
            actual = metricas_actuales()
            assert actual is not None
            actual.consultas += 2
            actual.bytes_enviados += BYTES_POR_MB
            actual.bytes_recibidos += BYTES_POR_MB // 2

    app.dependency_overrides[get_db] = lambda: _SesionConTrafico()
    try:
        with caplog.at_level(logging.INFO, logger="app.metricas_db"):
            respuesta = TestClient(app).get("/health")
    finally:
        app.dependency_overrides.clear()

    assert respuesta.status_code == 200
    linea = _lineas_metricas(caplog)[0]
    assert linea["consultas"] == "2"
    assert linea["mb_enviados"] == "1.000000"
    assert linea["mb_recibidos"] == "0.500000"
    assert linea["mb_totales"] == "1.500000"
    assert linea["mb_por_segundo"] == "3.000000"
    assert linea["duracion_ms"] == "500.00"
    assert linea["duracion_s"] == "0.5000"


@pytest.mark.parametrize("delta_s", [0.0, DURACION_MINIMA_S / 10])
def test_middleware_duracion_cero_o_infima_no_divide_por_cero(
    client_sqlite: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    delta_s: float,
) -> None:
    tiempos = iter([50.0, 50.0 + delta_s])
    monkeypatch.setattr("app.metricas_db.perf_counter", lambda: next(tiempos))

    with caplog.at_level(logging.INFO, logger="app.metricas_db"):
        respuesta = client_sqlite.get("/health")

    assert respuesta.status_code == 200
    linea = _lineas_metricas(caplog)[0]
    assert linea["consultas"] == "1"
    assert linea["mb_enviados"] == f"{len('SELECT 1') / BYTES_POR_MB:.6f}"
    assert linea["mb_por_segundo"] == "0.000000"
    assert linea["duracion_ms"] == "0.00"
    assert linea["duracion_s"] == "0.0000"


def test_dos_requests_no_mezclan_contadores(
    client_sqlite: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.metricas_db"):
        client_sqlite.get("/health")
        client_sqlite.get("/health")

    lineas = _lineas_metricas(caplog)
    assert [linea["consultas"] for linea in lineas] == ["1", "1"]
    assert lineas[0]["mb_enviados"] == lineas[1]["mb_enviados"]
    assert lineas[0]["mb_totales"] == lineas[1]["mb_totales"]
    assert metricas_actuales() is None


def test_ruta_inexistente_404_sin_consultas(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.metricas_db"):
        respuesta = client.get("/api/no-existe?token=abc")

    assert respuesta.status_code == 404
    linea = _lineas_metricas(caplog)[0]
    assert linea["ruta"] == RUTA_DESCONOCIDA
    assert linea["status"] == "404"
    assert linea["consultas"] == "0"
    assert "no-existe" not in linea.string


def test_error_400_tambien_emite_la_linea(
    client: TestClient, auth_headers, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.metricas_db"):
        respuesta = client.post(
            "/api/documents",
            headers=auth_headers("omint"),
        )

    assert respuesta.status_code == 400
    linea = _lineas_metricas(caplog)[0]
    assert linea["ruta"] == "/api/documents"
    assert linea["status"] == "400"


def test_error_500_no_controlado_emite_status_500(
    db_falsa: object,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _explotar(**_kwargs: object) -> IngestionResult:
        raise RuntimeError("detalle interno")

    monkeypatch.setattr("app.api.documents.ingest_pdf_document", _explotar)
    app.dependency_overrides[get_db] = lambda: db_falsa
    try:
        with caplog.at_level(logging.INFO, logger="app.metricas_db"):
            respuesta = TestClient(app, raise_server_exceptions=False).post(
                "/api/documents",
                headers=auth_headers("omint"),
                files={"file": ("manual.pdf", b"%PDF-1.4 texto", "application/pdf")},
            )
    finally:
        app.dependency_overrides.clear()

    assert respuesta.status_code == 500
    linea = _lineas_metricas(caplog)[0]
    assert linea["status"] == "500"
    assert "detalle interno" not in linea.string


def test_metricas_apagadas_no_emiten_la_linea(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(settings, "metricas_db", False)

    with caplog.at_level(logging.INFO, logger="app.metricas_db"):
        respuesta = client.get("/api/no-existe")

    assert respuesta.status_code == 404
    assert _lineas_metricas(caplog) == []


def test_metricas_db_por_defecto_y_desde_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import Settings

    monkeypatch.delenv("METRICAS_DB", raising=False)
    assert Settings(_env_file=None).metricas_db is True
    monkeypatch.setenv("METRICAS_DB", "false")
    assert Settings(_env_file=None).metricas_db is False

