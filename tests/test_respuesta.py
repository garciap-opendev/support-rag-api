"""Tests unitarios de POST /api/responder y configuración AGENTE_URL / AGENTE_TIMEOUT_SEGUNDOS."""

import asyncio
from collections.abc import Callable
import json
import logging
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
import pytest

from app.api.respuesta import (
    MENSAJE_AGENTE_NO_DISPONIBLE,
    MENSAJE_AGENTE_RESPUESTA_INVALIDA,
    MENSAJE_AGENTE_TIMEOUT,
    crear_cliente_agente,
)
from app.config import JWT_SECRET_MIN_LENGTH, Settings, settings

_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_VALIDO = "a" * JWT_SECRET_MIN_LENGTH
_CHUNK_ID_1 = "7f526df8-df1d-4c85-8a49-61f0aa287d63"
_URL_AGENTE_INTERNA = "http://agente-interno-privado:8001"


def _respuesta_agente_200() -> dict:
    return {
        "answer": "Para reiniciar el equipo, mantenga presionado el botón durante diez segundos [1].",
        "sufficientEvidence": True,
        "citations": [
            {
                "n": 1,
                "chunkId": _CHUNK_ID_1,
                "filename": "chico.pdf",
                "source": "upload",
                "repo": None,
                "path": None,
                "page": 1,
            }
        ],
        "inventedCitations": [],
        "fragmentsRequested": 1,
        "fragmentsRead": 1,
        "model": "gemini-flash-lite-latest",
        "durationMs": 1420,
    }


def _respuesta_agente_sin_evidencia() -> dict:
    return {
        "answer": "No encontramos información suficiente en la documentación para responder esta consulta.",
        "sufficientEvidence": False,
        "citations": [],
        "inventedCitations": [],
        "fragmentsRequested": 0,
        "fragmentsRead": 0,
        "model": None,
        "durationMs": 2,
    }


def _mock_agente(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    agente_url: str = _URL_AGENTE_INTERNA,
) -> list[httpx.Request]:
    """Intercepta el cliente httpx hacia el agente usando `httpx.MockTransport`."""
    capturados: list[httpx.Request] = []

    def _wrapper(request: httpx.Request) -> httpx.Response:
        capturados.append(request)
        return handler(request)

    transport = httpx.MockTransport(_wrapper)
    monkeypatch.setattr(settings, "agente_url", agente_url)
    monkeypatch.setattr(
        "app.api.respuesta.crear_cliente_agente",
        lambda: httpx.AsyncClient(
            transport=transport,
            timeout=settings.agente_timeout_segundos,
            follow_redirects=False,
        ),
    )
    return capturados


# --- Autenticación y validaciones previas (sin llamar al agente) ----------------


@pytest.mark.parametrize(
    ("headers", "codigo_esperado"),
    [
        ({}, "TOKEN_MISSING"),
        ({"Authorization": "Bearer token-mal-formado"}, "TOKEN_INVALID"),
    ],
)
def test_responder_token_invalido_o_faltante_401_sin_llamar_agente(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
    codigo_esperado: str,
) -> None:
    """Sin token o con token inválido -> 401 estándar de la API y cero llamadas al agente."""
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=_respuesta_agente_200()),
    )

    resp = client.post(
        "/api/responder",
        headers=headers,
        json={"question": "¿Cómo reinicio el equipo?", "evidenceIds": [_CHUNK_ID_1]},
    )

    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"
    cuerpo = resp.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == codigo_esperado
    assert len(capturados) == 0


def test_responder_token_expirado_401_sin_llamar_agente(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Token vencido -> 401 TOKEN_EXPIRED sin llamar al agente."""
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=_respuesta_agente_200()),
    )

    resp = client.post(
        "/api/responder",
        headers=auth_headers("omint", minutos=-5),
        json={"question": "¿Cómo reinicio el equipo?", "evidenceIds": []},
    )

    assert resp.status_code == 401
    assert resp.json()["error"] == "TOKEN_EXPIRED"
    assert len(capturados) == 0


def test_responder_cliente_inexistente_400_sin_llamar_agente(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cliente inexistente en DB -> 400 UNKNOWN_CLIENT sin llamar al agente."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = None
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=_respuesta_agente_200()),
    )

    resp = client.post(
        "/api/responder",
        headers=auth_headers("fantasma"),
        json={"question": "¿Cómo reinicio el equipo?", "evidenceIds": []},
    )

    assert resp.status_code == 400
    assert resp.json()["error"] == "UNKNOWN_CLIENT"
    assert len(capturados) == 0


@pytest.mark.parametrize("pregunta_vacia", ["", "   ", "\n\t  "])
def test_responder_pregunta_vacia_400_sin_llamar_agente(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    pregunta_vacia: str,
) -> None:
    """Pregunta vacía o solo espacios -> 400 BAD_REQUEST sin llamar al agente."""
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=_respuesta_agente_200()),
    )

    resp = client.post(
        "/api/responder",
        headers=auth_headers("omint"),
        json={"question": pregunta_vacia, "evidenceIds": []},
    )

    assert resp.status_code == 400
    cuerpo = resp.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "BAD_REQUEST"
    assert len(capturados) == 0


def test_responder_pregunta_demasiado_larga_400_sin_llamar_agente(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pregunta mayor a MAX_QUERY_CHARS -> 400 QUERY_TOO_LONG sin llamar al agente."""
    monkeypatch.setattr(settings, "max_query_chars", 50)
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=_respuesta_agente_200()),
    )

    resp = client.post(
        "/api/responder",
        headers=auth_headers("omint"),
        json={"question": "a" * 51, "evidenceIds": [_CHUNK_ID_1]},
    )

    assert resp.status_code == 400
    cuerpo = resp.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "QUERY_TOO_LONG"
    assert "50" in cuerpo["mensaje"]
    assert len(capturados) == 0


def test_responder_campos_extra_o_faltantes_422_sin_llamar_agente(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Body con campos extra o sin evidenceIds -> 422 VALIDATION_ERROR sin llamar al agente."""
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=_respuesta_agente_200()),
    )

    resp_extra = client.post(
        "/api/responder",
        headers=auth_headers("omint"),
        json={"question": "¿Hola?", "evidenceIds": [], "extra": 1},
    )
    resp_faltante = client.post(
        "/api/responder",
        headers=auth_headers("omint"),
        json={"question": "¿Hola?"},
    )

    assert resp_extra.status_code == 422
    assert resp_extra.json()["error"] == "VALIDATION_ERROR"
    assert resp_faltante.status_code == 422
    assert resp_faltante.json()["error"] == "VALIDATION_ERROR"
    assert len(capturados) == 0


# --- Reenvío 200 OK y contrato --------------------------------------------------


def test_responder_200_devuelve_tal_cual_y_reenvia_authorization_y_body(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """200 del agente se devuelve idéntico; reenvía Authorization y body {question, evidenceIds}."""
    esperado = _respuesta_agente_200()
    headers = auth_headers("omint")
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=esperado),
    )

    resp = client.post(
        "/api/responder",
        headers=headers,
        json={
            "question": "¿Cómo reinicio el equipo?",
            "evidenceIds": [_CHUNK_ID_1],
        },
    )

    assert resp.status_code == 200
    assert resp.json() == esperado
    assert len(capturados) == 1

    req_agente = capturados[0]
    assert req_agente.method == "POST"
    assert str(req_agente.url) == f"{_URL_AGENTE_INTERNA}/responder"
    assert req_agente.headers["authorization"] == headers["Authorization"]
    assert json.loads(req_agente.content.decode("utf-8")) == {
        "question": "¿Cómo reinicio el equipo?",
        "evidenceIds": [_CHUNK_ID_1],
    }


def test_responder_200_sin_evidencia_se_devuelve_tal_cual(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """200 con sufficientEvidence=false y model=null se propaga sin alterar."""
    esperado = _respuesta_agente_sin_evidencia()
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=esperado),
    )

    resp = client.post(
        "/api/responder",
        headers=auth_headers("omint"),
        json={"question": "¿Algo fuera de manual?", "evidenceIds": []},
    )

    assert resp.status_code == 200
    assert resp.json() == esperado
    assert len(capturados) == 1
    assert json.loads(capturados[0].content.decode("utf-8")) == {
        "question": "¿Algo fuera de manual?",
        "evidenceIds": [],
    }


def test_responder_no_valida_uuids_y_propaga_400_del_agente(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La API delega la validación de UUIDs al agente y propaga su 400 INVALID_EVIDENCE_IDS."""
    error_agente = {
        "error": "INVALID_EVIDENCE_IDS",
        "mensaje": "Se recibió 1 ID de evidencia con formato UUID inválido.",
    }
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(400, json=error_agente),
    )

    resp = client.post(
        "/api/responder",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona?", "evidenceIds": ["no-es-un-uuid"]},
    )

    assert resp.status_code == 400
    assert resp.json() == error_agente
    assert len(capturados) == 1
    assert json.loads(capturados[0].content.decode("utf-8")) == {
        "question": "¿Cómo funciona?",
        "evidenceIds": ["no-es-un-uuid"],
    }


# --- Propagación de errores del agente ------------------------------------------


@pytest.mark.parametrize(
    ("status_code", "codigo", "mensaje"),
    [
        (
            503,
            "LLM_RATE_LIMITED",
            "El proveedor de lenguaje rechazó la solicitud por límite de cuota. Intentá de nuevo más tarde.",
        ),
        (
            502,
            "FRAGMENTS_UNAVAILABLE",
            "No se pudieron obtener los fragmentos de documentación.",
        ),
        (
            502,
            "LLM_UNAVAILABLE",
            "No se pudo obtener respuesta del proveedor de lenguaje.",
        ),
        (400, "TOO_MANY_EVIDENCE_IDS", "Se enviaron más de 20 IDs de evidencia."),
        (422, "VALIDATION_ERROR", "Los datos enviados no son válidos."),
        (500, "INTERNAL_ERROR", "Ocurrió un error interno. Intentá de nuevo más tarde."),
    ],
)
def test_responder_propaga_errores_estandar_del_agente(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    codigo: str,
    mensaje: str,
) -> None:
    """Errores {error, mensaje} del agente se propagan con el mismo status y cuerpo."""
    cuerpo_agente = {"error": codigo, "mensaje": mensaje}
    _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(status_code, json=cuerpo_agente),
    )

    resp = client.post(
        "/api/responder",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona?", "evidenceIds": [_CHUNK_ID_1]},
    )

    assert resp.status_code == status_code
    assert resp.json() == cuerpo_agente


def test_responder_propaga_401_del_agente_con_www_authenticate(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un 401 del agente se propaga junto con WWW-Authenticate si viene presente."""
    cuerpo_agente = {"error": "TOKEN_INVALID", "mensaje": "El token es inválido."}
    _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(
            401,
            json=cuerpo_agente,
            headers={"WWW-Authenticate": "Bearer"},
        ),
    )

    resp = client.post(
        "/api/responder",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona?", "evidenceIds": [_CHUNK_ID_1]},
    )

    assert resp.status_code == 401
    assert resp.json() == cuerpo_agente
    assert resp.headers.get("www-authenticate") == "Bearer"


# --- Errores de transporte / respuesta inválida del agente ----------------------


def test_responder_connection_error_503_agent_unavailable_sin_exponer_url(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fallo de conexión hacia el agente -> 503 AGENT_UNAVAILABLE, sin reintentos ni AGENTE_URL."""
    headers = auth_headers("omint")

    def _fallo_conexion(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"Connection refused to {_URL_AGENTE_INTERNA}/responder",
            request=request,
        )

    capturados = _mock_agente(monkeypatch, _fallo_conexion)

    resp = client.post(
        "/api/responder",
        headers=headers,
        json={"question": "¿Cómo funciona?", "evidenceIds": [_CHUNK_ID_1]},
    )

    assert resp.status_code == 503
    cuerpo = resp.json()
    assert cuerpo == {
        "error": "AGENT_UNAVAILABLE",
        "mensaje": MENSAJE_AGENTE_NO_DISPONIBLE,
    }
    assert _URL_AGENTE_INTERNA not in resp.text
    assert headers["Authorization"] not in resp.text
    assert "ConnectError" not in resp.text
    assert len(capturados) == 1


@pytest.mark.parametrize(
    "exc_cls",
    [httpx.ReadTimeout, httpx.ConnectTimeout],
)
def test_responder_timeout_504_agent_timeout_sin_exponer_url(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    exc_cls: type[httpx.TimeoutException],
) -> None:
    """Timeout hacia el agente -> 504 AGENT_TIMEOUT, sin reintentos ni AGENTE_URL."""
    headers = auth_headers("omint")

    def _timeout(request: httpx.Request) -> httpx.Response:
        raise exc_cls(
            f"Timeout calling {_URL_AGENTE_INTERNA}/responder",
            request=request,
        )

    capturados = _mock_agente(monkeypatch, _timeout)

    resp = client.post(
        "/api/responder",
        headers=headers,
        json={"question": "¿Cómo funciona?", "evidenceIds": [_CHUNK_ID_1]},
    )

    assert resp.status_code == 504
    cuerpo = resp.json()
    assert cuerpo == {
        "error": "AGENT_TIMEOUT",
        "mensaje": MENSAJE_AGENTE_TIMEOUT,
    }
    assert _URL_AGENTE_INTERNA not in resp.text
    assert headers["Authorization"] not in resp.text
    assert exc_cls.__name__ not in resp.text
    assert len(capturados) == 1


@pytest.mark.parametrize(
    "respuesta_upstream",
    [
        httpx.Response(200, content=b"<html>no soy json</html>"),
        httpx.Response(502, content=b"Bad Gateway"),
        httpx.Response(200, json={"inesperado": True}),
        httpx.Response(200, json=["no", "es", "objeto"]),
        httpx.Response(500, json={"detail": f"fallo en {_URL_AGENTE_INTERNA}"}),
        httpx.Response(302, headers={"Location": "https://ejemplo.invalid"}),
    ],
)
def test_responder_respuesta_no_json_o_formato_inesperado_502_agent_invalid_response(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    respuesta_upstream: httpx.Response,
) -> None:
    """Respuesta no JSON o con formato inesperado -> 502 AGENT_INVALID_RESPONSE sin filtrar URL."""
    _mock_agente(monkeypatch, lambda _req: respuesta_upstream)

    resp = client.post(
        "/api/responder",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona?", "evidenceIds": [_CHUNK_ID_1]},
    )

    assert resp.status_code == 502
    cuerpo = resp.json()
    assert cuerpo == {
        "error": "AGENT_INVALID_RESPONSE",
        "mensaje": MENSAJE_AGENTE_RESPUESTA_INVALIDA,
    }
    assert _URL_AGENTE_INTERNA not in resp.text


# --- Logging y OpenAPI ----------------------------------------------------------


def test_responder_log_registra_metadatos_sin_pregunta_token_respuesta_ni_url(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Emite log con clienteId, largo, cantidad de IDs, código y duración; nunca datos sensibles."""
    pregunta_secreta = "¿Cuál es el código confidencial XYZ-999?"
    respuesta_secreta = "El procedimiento confidencial secreto-ABC indica reiniciar [1]."
    payload = _respuesta_agente_200()
    payload["answer"] = respuesta_secreta
    headers = auth_headers("omint")
    token_puro = headers["Authorization"].removeprefix("Bearer ")

    _mock_agente(monkeypatch, lambda _req: httpx.Response(200, json=payload))

    with caplog.at_level(logging.INFO, logger="app.api.respuesta"):
        resp = client.post(
            "/api/responder",
            headers=headers,
            json={"question": pregunta_secreta, "evidenceIds": [_CHUNK_ID_1]},
        )

    assert resp.status_code == 200
    registros = [r for r in caplog.records if r.name == "app.api.respuesta"]
    assert len(registros) == 1
    linea = registros[0].getMessage()
    assert "POST /api/responder" in linea
    assert "clienteId=omint" in linea
    assert f"largo_pregunta={len(pregunta_secreta)}" in linea
    assert "evidence_ids=1" in linea
    assert "codigo=200" in linea
    assert "duracion_ms=" in linea

    for sensible in (pregunta_secreta, respuesta_secreta, token_puro, _URL_AGENTE_INTERNA):
        assert sensible not in caplog.text


def test_responder_aparece_en_openapi_con_campos_del_contrato(
    client: TestClient,
) -> None:
    """POST /api/responder y ResponderResponse aparecen en el esquema OpenAPI."""
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    esquema = resp.json()

    assert "/api/responder" in esquema["paths"]
    assert "post" in esquema["paths"]["/api/responder"]

    schemas = esquema["components"]["schemas"]
    assert "ResponderResponse" in schemas
    propiedades = set(schemas["ResponderResponse"]["properties"].keys())
    assert propiedades == {
        "answer",
        "sufficientEvidence",
        "citations",
        "inventedCitations",
        "fragmentsRequested",
        "fragmentsRead",
        "model",
        "durationMs",
    }
    assert "CitaRespuesta" in schemas
    assert set(schemas["CitaRespuesta"]["properties"].keys()) == {
        "n",
        "chunkId",
        "filename",
        "source",
        "repo",
        "path",
        "page",
    }


def test_crear_cliente_agente_usa_timeout_configurado_y_no_sigue_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El cliente HTTP por defecto aplica AGENTE_TIMEOUT_SEGUNDOS y desactiva redirects."""
    monkeypatch.setattr(settings, "agente_timeout_segundos", 75.5)
    cliente = crear_cliente_agente()
    try:
        assert cliente.timeout.read == 75.5
        assert cliente.timeout.connect == 75.5
        assert cliente.follow_redirects is False
    finally:
        asyncio.run(cliente.aclose())


# --- Validación de Settings (AGENTE_URL y AGENTE_TIMEOUT_SEGUNDOS) --------------


def test_settings_agente_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin variables en el entorno, AGENTE_URL apunta al servicio Docker y timeout es 90."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.delenv("AGENTE_URL", raising=False)
    monkeypatch.delenv("AGENTE_TIMEOUT_SEGUNDOS", raising=False)

    cfg = Settings(_env_file=None)

    assert cfg.agente_url == "http://agente:8001"
    assert "localhost" not in cfg.agente_url
    assert cfg.agente_timeout_segundos == 90


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("http://agente:8001", "http://agente:8001"),
        ("http://agente:8001/", "http://agente:8001"),
        ("  https://agente.interno:8443///  ", "https://agente.interno:8443"),
        ("https://agente.interno/base/", "https://agente.interno/base"),
    ],
)
def test_settings_agente_url_normaliza_barra_final(
    monkeypatch: pytest.MonkeyPatch,
    entrada: str,
    esperado: str,
) -> None:
    """AGENTE_URL válida se normaliza quitando espacios y barras finales."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.setenv("AGENTE_URL", entrada)

    cfg = Settings(_env_file=None)

    assert cfg.agente_url == esperado


@pytest.mark.parametrize(
    "url_invalida",
    [
        "",
        "   ",
        "agente:8001",
        "ftp://agente:8001",
        "http://",
        "https://",
        "http://:8001",
        "http://agente:abc",
        "http://agente 8001",
        "http://agente:8001?foo=bar",
        "http://agente:8001#frag",
    ],
)
def test_settings_agente_url_invalida_falla_arranque(
    monkeypatch: pytest.MonkeyPatch,
    url_invalida: str,
) -> None:
    """AGENTE_URL sin http(s)://, sin host o mal formada falla la validación de Settings."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.setenv("AGENTE_URL", url_invalida)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("timeout_invalido", ["0", "-10"])
def test_settings_agente_timeout_invalido_falla_arranque(
    monkeypatch: pytest.MonkeyPatch,
    timeout_invalido: str,
) -> None:
    """AGENTE_TIMEOUT_SEGUNDOS debe ser mayor que 0."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.setenv("AGENTE_TIMEOUT_SEGUNDOS", timeout_invalido)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)
