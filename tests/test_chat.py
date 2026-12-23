"""Tests unitarios de POST /api/chat."""

from collections.abc import Callable
import json
import logging
from unittest.mock import MagicMock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from app.api.chat import (
    MENSAJE_SIN_EVIDENCIA,
    RESPUESTA_AGRADECIMIENTO,
    RESPUESTA_DESPEDIDA,
    RESPUESTA_SALUDO,
    crear_cliente_agente_sync,
)
from app.api.respuesta import (
    MENSAJE_AGENTE_NO_DISPONIBLE,
    MENSAJE_AGENTE_RESPUESTA_INVALIDA,
    MENSAJE_AGENTE_TIMEOUT,
)
from app.config import settings
from app.services.busqueda import ResultadoBusqueda

_URL_AGENTE_INTERNA = "http://agente-interno-privado:8001"
_CHUNK_ID_1 = UUID("7f526df8-df1d-4c85-8a49-61f0aa287d63")
_CHUNK_ID_2 = UUID("8f526df8-df1d-4c85-8a49-61f0aa287d64")


@pytest.fixture(autouse=True)
def _config_evidencia_por_defecto(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fija parámetros de evidencia estables para no depender del `.env` local."""
    monkeypatch.setattr(settings, "evidencia_backend", "umbral")
    monkeypatch.setattr(settings, "umbral_evidencia", 0.865)
    monkeypatch.setattr(settings, "evidencia_score_minimo", 0.84)
    monkeypatch.setattr(settings, "evidencia_max_fragmentos", 20)
    monkeypatch.setattr(settings, "evidencia_max_caracteres", 0)
    monkeypatch.setattr(settings, "max_query_chars", 1000)


def _resultado(
    score: float,
    *,
    fragmento: str = "Para registrar un débito ingrese a la pestaña Débitos.",
    filename: str = "manual.pdf",
    chunk_id: UUID | None = None,
) -> ResultadoBusqueda:
    return ResultadoBusqueda(
        fragmento=fragmento,
        score=score,
        document_id=uuid4(),
        filename=filename,
        source="upload",
        repo=None,
        path=None,
        pagina=1,
        chunk_index=0,
        chunk_id=chunk_id or _CHUNK_ID_1,
    )


def _respuesta_responder_200(
    *,
    answer: str = "Para registrar un débito ingrese a la pestaña Débitos [1].",
    chunk_id: UUID = _CHUNK_ID_1,
) -> dict:
    return {
        "answer": answer,
        "sufficientEvidence": True,
        "citations": [
            {
                "n": 1,
                "chunkId": str(chunk_id),
                "filename": "manual.pdf",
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
        "durationMs": 520,
    }


def _mock_buscar(
    monkeypatch: pytest.MonkeyPatch,
    return_value: list[ResultadoBusqueda] | None = None,
    *,
    side_effect: Callable | None = None,
) -> MagicMock:
    mock = MagicMock()
    if side_effect is not None:
        mock.side_effect = side_effect
    else:
        mock.return_value = return_value if return_value is not None else []
    monkeypatch.setattr("app.api.consulta.buscar_fragmentos", mock)
    return mock


def _mock_agente(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    agente_url: str = _URL_AGENTE_INTERNA,
) -> list[httpx.Request]:
    capturados: list[httpx.Request] = []

    def _wrapper(request: httpx.Request) -> httpx.Response:
        capturados.append(request)
        return handler(request)

    transport = httpx.MockTransport(_wrapper)
    monkeypatch.setattr(settings, "agente_url", agente_url)
    monkeypatch.setattr(
        "app.api.chat.crear_cliente_agente_sync",
        lambda: httpx.Client(
            transport=transport,
            timeout=settings.agente_timeout_segundos,
            follow_redirects=False,
        ),
    )
    return capturados


# --- Primer mensaje (sin historial) ---------------------------------------------


def test_chat_primer_mensaje_no_llama_reescribir_y_usa_original(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin historial, no llama a /reescribir, busca con k=20 y searchQuestion es la original."""
    headers = auth_headers("omint")
    mock_buscar = _mock_buscar(monkeypatch, [_resultado(0.92, chunk_id=_CHUNK_ID_1)])
    respuesta_agente = _respuesta_responder_200(chunk_id=_CHUNK_ID_1)
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=respuesta_agente),
    )

    resp = client.post(
        "/api/chat",
        headers=headers,
        json={"message": "  ¿Cómo registro un débito?  "},
    )

    assert resp.status_code == 200
    assert resp.json() == {
        "answer": respuesta_agente["answer"],
        "citations": respuesta_agente["citations"],
        "sufficientEvidence": True,
        "searchQuestion": "¿Cómo registro un débito?",
    }
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Cómo registro un débito?", 20, repos=None
    )
    assert len(capturados) == 1
    assert str(capturados[0].url) == f"{_URL_AGENTE_INTERNA}/responder"
    assert capturados[0].headers["authorization"] == headers["Authorization"]
    assert json.loads(capturados[0].content.decode("utf-8")) == {
        "question": "¿Cómo registro un débito?",
        "evidenceIds": [str(_CHUNK_ID_1)],
        "history": [],
    }


# --- Con historial (reescritura + búsqueda + respuesta con original) ------------


def test_chat_con_historial_busca_con_reescrita_y_responde_con_original(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con historial, reescribe para buscar y envía el mensaje ORIGINAL y el historial a /responder."""
    headers = auth_headers("omint")
    historial = [
        {"role": "user", "content": "¿Cómo registro un débito?"},
        {"role": "assistant", "content": "Ingrese a la pestaña Débitos [1]."},
    ]
    pregunta_reescrita = "¿Cómo registro un débito si la orden está cerrada?"
    mock_buscar = _mock_buscar(monkeypatch, [_resultado(0.91, chunk_id=_CHUNK_ID_1)])
    respuesta_agente = _respuesta_responder_200(
        answer="Si la orden está cerrada, solicite la reapertura [1].",
        chunk_id=_CHUNK_ID_1,
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/reescribir":
            return httpx.Response(200, json={"question": pregunta_reescrita})
        if request.url.path == "/responder":
            return httpx.Response(200, json=respuesta_agente)
        raise AssertionError(f"Ruta inesperada: {request.url.path}")

    capturados = _mock_agente(monkeypatch, _handler)

    resp = client.post(
        "/api/chat",
        headers=headers,
        json={"message": "¿Y si está cerrada?", "history": historial},
    )

    assert resp.status_code == 200
    assert resp.json() == {
        "answer": respuesta_agente["answer"],
        "citations": respuesta_agente["citations"],
        "sufficientEvidence": True,
        "searchQuestion": pregunta_reescrita,
    }
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", pregunta_reescrita, 20, repos=None
    )

    assert len(capturados) == 2
    req_reescribir, req_responder = capturados
    assert req_reescribir.url.path == "/reescribir"
    assert req_reescribir.headers["authorization"] == headers["Authorization"]
    assert json.loads(req_reescribir.content.decode("utf-8")) == {
        "message": "¿Y si está cerrada?",
        "history": historial,
    }
    assert req_responder.url.path == "/responder"
    assert req_responder.headers["authorization"] == headers["Authorization"]
    assert json.loads(req_responder.content.decode("utf-8")) == {
        "question": "¿Y si está cerrada?",
        "evidenceIds": [str(_CHUNK_ID_1)],
        "history": historial,
    }


# --- Fallos de /reescribir (fallback al mensaje original + warning) -------------


@pytest.mark.parametrize(
    "modo_fallo",
    ["http_502", "timeout", "connect_error", "vacia", "demasiado_larga", "json_invalido"],
)
def test_chat_si_reescribir_falla_sigue_con_original_y_loguea_warning(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    modo_fallo: str,
) -> None:
    """Ante fallo, vacío o exceso de largo en /reescribir, usa el mensaje original y registra warning."""
    monkeypatch.setattr(settings, "max_query_chars", 50)
    mock_buscar = _mock_buscar(monkeypatch, [_resultado(0.91, chunk_id=_CHUNK_ID_1)])
    respuesta_agente = _respuesta_responder_200(chunk_id=_CHUNK_ID_1)
    historial = [{"role": "user", "content": "¿Cómo registro un débito?"}]

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/reescribir":
            if modo_fallo == "http_502":
                return httpx.Response(502, json={"error": "LLM_UNAVAILABLE", "mensaje": "error"})
            if modo_fallo == "timeout":
                raise httpx.ReadTimeout("timeout", request=request)
            if modo_fallo == "connect_error":
                raise httpx.ConnectError("sin conexión", request=request)
            if modo_fallo == "vacia":
                return httpx.Response(200, json={"question": "   "})
            if modo_fallo == "demasiado_larga":
                return httpx.Response(200, json={"question": "x" * 51})
            return httpx.Response(200, content=b"no-json")
        return httpx.Response(200, json=respuesta_agente)

    _mock_agente(monkeypatch, _handler)

    with caplog.at_level(logging.WARNING, logger="app.api.chat"):
        resp = client.post(
            "/api/chat",
            headers=auth_headers("omint"),
            json={"message": "¿Y si está cerrada?", "history": historial},
        )

    assert resp.status_code == 200
    assert resp.json()["searchQuestion"] == "¿Y si está cerrada?"
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Y si está cerrada?", 20, repos=None
    )
    warnings = [r for r in caplog.records if r.name == "app.api.chat" and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "reescritura fallida" in warnings[0].getMessage()


# --- Sin evidencia --------------------------------------------------------------


def test_chat_sin_evidencia_no_llama_responder(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin evidencia suficiente, devuelve texto fijo y no llama a /responder."""
    _mock_buscar(monkeypatch, [_resultado(0.70)])
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=_respuesta_responder_200()),
    )

    resp = client.post(
        "/api/chat",
        headers=auth_headers("omint"),
        json={"message": "¿Cuál es el pronóstico del clima?"},
    )

    assert resp.status_code == 200
    assert resp.json() == {
        "answer": MENSAJE_SIN_EVIDENCIA,
        "citations": [],
        "sufficientEvidence": False,
        "searchQuestion": "¿Cuál es el pronóstico del clima?",
    }
    assert len(capturados) == 0


# --- Saludos, agradecimientos y despedidas --------------------------------------


@pytest.mark.parametrize(
    ("mensaje", "respuesta_esperada"),
    [
        ("Hola", RESPUESTA_SALUDO),
        ("¡HOLA!!!", RESPUESTA_SALUDO),
        ("Buenos días.", RESPUESTA_SALUDO),
        ("buen día!", RESPUESTA_SALUDO),
        ("¡Muchas gracias!", RESPUESTA_AGRADECIMIENTO),
        ("Gracias", RESPUESTA_AGRADECIMIENTO),
        ("Adiós!", RESPUESTA_DESPEDIDA),
        ("Chau.", RESPUESTA_DESPEDIDA),
        ("Hasta luego", RESPUESTA_DESPEDIDA),
    ],
)
def test_chat_saludo_agradecimiento_o_despedida_responde_fijo_sin_buscar_ni_llm(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    mensaje: str,
    respuesta_esperada: str,
) -> None:
    """Mensajes puramente de cortesía responden fijo sin buscar ni llamar al agente."""
    mock_buscar = _mock_buscar(monkeypatch, [_resultado(0.95)])
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=_respuesta_responder_200()),
    )

    resp = client.post(
        "/api/chat",
        headers=auth_headers("omint"),
        json={
            "message": mensaje,
            "history": [{"role": "user", "content": "Consulta anterior"}],
        },
    )

    assert resp.status_code == 200
    assert resp.json() == {
        "answer": respuesta_esperada,
        "citations": [],
        "sufficientEvidence": False,
        "searchQuestion": None,
    }
    mock_buscar.assert_not_called()
    assert len(capturados) == 0


def test_chat_saludo_con_pregunta_si_busca_y_responde(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """'Hola, ¿cómo registro un débito?' NO entra en saludo; busca y llama a /responder."""
    pregunta = "Hola, ¿cómo registro un débito?"
    mock_buscar = _mock_buscar(monkeypatch, [_resultado(0.93, chunk_id=_CHUNK_ID_1)])
    respuesta_agente = _respuesta_responder_200(chunk_id=_CHUNK_ID_1)
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=respuesta_agente),
    )

    resp = client.post(
        "/api/chat",
        headers=auth_headers("omint"),
        json={"message": pregunta},
    )

    assert resp.status_code == 200
    cuerpo = resp.json()
    assert cuerpo["sufficientEvidence"] is True
    assert cuerpo["searchQuestion"] == pregunta
    assert cuerpo["citations"] == respuesta_agente["citations"]
    mock_buscar.assert_called_once_with(db_falsa, "omint", pregunta, 20, repos=None)
    assert len(capturados) == 1
    assert capturados[0].url.path == "/responder"


# --- Autenticación y aislamiento multicliente -----------------------------------


def test_chat_sin_token_devuelve_401(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin header Authorization -> 401 TOKEN_MISSING sin buscar ni llamar al agente."""
    mock_buscar = _mock_buscar(monkeypatch, [_resultado(0.95)])
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(200, json=_respuesta_responder_200()),
    )

    resp = client.post("/api/chat", json={"message": "¿Cómo registro un débito?"})

    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"
    assert resp.json()["error"] == "TOKEN_MISSING"
    mock_buscar.assert_not_called()
    assert len(capturados) == 0


def test_chat_un_cliente_no_recibe_evidencia_de_otro(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El cliente sale solo del token; un cliente nunca recibe evidencia de otro."""
    evidencia_por_cliente = {
        "cliente-a": [_resultado(0.94, fragmento="Manual privado A.", chunk_id=_CHUNK_ID_1)],
        "cliente-b": [],
    }
    _mock_buscar(
        monkeypatch,
        side_effect=lambda _db, cliente_id, _pregunta, _k, repos=None: evidencia_por_cliente.get(
            cliente_id, []
        ),
    )
    capturados = _mock_agente(
        monkeypatch,
        lambda _req: httpx.Response(
            200,
            json=_respuesta_responder_200(
                answer="Manual privado A [1].", chunk_id=_CHUNK_ID_1
            ),
        ),
    )

    # cliente-b no ve la evidencia de cliente-a y ni siquiera llega a /responder.
    resp_b = client.post(
        "/api/chat",
        headers=auth_headers("cliente-b"),
        json={"message": "¿Qué dice el manual privado A?"},
    )
    assert resp_b.status_code == 200
    assert resp_b.json()["sufficientEvidence"] is False
    assert resp_b.json()["citations"] == []
    assert len(capturados) == 0

    # cliente-a sí recibe su propia evidencia y su propio token se reenvía al agente.
    headers_a = auth_headers("cliente-a")
    resp_a = client.post(
        "/api/chat",
        headers=headers_a,
        json={"message": "¿Qué dice el manual privado A?"},
    )
    assert resp_a.status_code == 200
    assert resp_a.json()["sufficientEvidence"] is True
    assert resp_a.json()["citations"][0]["chunkId"] == str(_CHUNK_ID_1)
    assert len(capturados) == 1
    assert capturados[0].headers["authorization"] == headers_a["Authorization"]

    # Intentar pasar clienteId en el body se rechaza con 422.
    resp_extra = client.post(
        "/api/chat",
        headers=auth_headers("cliente-b"),
        json={"message": "Hola", "clienteId": "cliente-a"},
    )
    assert resp_extra.status_code == 422
    assert resp_extra.json()["error"] == "VALIDATION_ERROR"


# --- Validaciones y errores del agente en /responder ----------------------------


def test_chat_validaciones_de_message_y_history(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "max_query_chars", 20)
    headers = auth_headers("omint")

    resp_vacio = client.post("/api/chat", headers=headers, json={"message": "   "})
    assert resp_vacio.status_code == 400
    assert resp_vacio.json()["error"] == "BAD_REQUEST"

    resp_largo = client.post("/api/chat", headers=headers, json={"message": "a" * 21})
    assert resp_largo.status_code == 400
    assert resp_largo.json()["error"] == "QUERY_TOO_LONG"

    resp_muchos = client.post(
        "/api/chat",
        headers=headers,
        json={
            "message": "ok",
            "history": [{"role": "user", "content": "hola"}] * 201,
        },
    )
    assert resp_muchos.status_code == 422
    assert resp_muchos.json()["error"] == "VALIDATION_ERROR"

    resp_item_largo = client.post(
        "/api/chat",
        headers=headers,
        json={
            "message": "ok",
            "history": [{"role": "user", "content": "x" * 8001}],
        },
    )
    assert resp_item_largo.status_code == 422
    assert resp_item_largo.json()["error"] == "VALIDATION_ERROR"


def test_chat_propaga_errores_y_traduce_fallos_de_responder(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_buscar(monkeypatch, [_resultado(0.92, chunk_id=_CHUNK_ID_2)])
    headers = auth_headers("omint")

    # Propaga error estándar del agente (ej. 503 LLM_RATE_LIMITED)
    error_agente = {"error": "LLM_RATE_LIMITED", "mensaje": "Límite de cuota."}
    _mock_agente(monkeypatch, lambda _req: httpx.Response(503, json=error_agente))
    resp_503 = client.post("/api/chat", headers=headers, json={"message": "¿Cómo funciona?"})
    assert resp_503.status_code == 503
    assert resp_503.json() == error_agente

    # Timeout -> 504 AGENT_TIMEOUT
    def _timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    _mock_agente(monkeypatch, _timeout)
    resp_504 = client.post("/api/chat", headers=headers, json={"message": "¿Cómo funciona?"})
    assert resp_504.status_code == 504
    assert resp_504.json() == {
        "error": "AGENT_TIMEOUT",
        "mensaje": MENSAJE_AGENTE_TIMEOUT,
    }

    # Conexión fallida -> 503 AGENT_UNAVAILABLE
    def _connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    _mock_agente(monkeypatch, _connect)
    resp_conn = client.post("/api/chat", headers=headers, json={"message": "¿Cómo funciona?"})
    assert resp_conn.status_code == 503
    assert resp_conn.json() == {
        "error": "AGENT_UNAVAILABLE",
        "mensaje": MENSAJE_AGENTE_NO_DISPONIBLE,
    }

    # Respuesta inválida -> 502 AGENT_INVALID_RESPONSE
    _mock_agente(monkeypatch, lambda _req: httpx.Response(200, content=b"<html>error</html>"))
    resp_502 = client.post("/api/chat", headers=headers, json={"message": "¿Cómo funciona?"})
    assert resp_502.status_code == 502
    assert resp_502.json() == {
        "error": "AGENT_INVALID_RESPONSE",
        "mensaje": MENSAJE_AGENTE_RESPUESTA_INVALIDA,
    }


# --- Logs sin datos sensibles ---------------------------------------------------


def test_chat_logs_no_contienen_mensaje_historial_search_question_respuesta_ni_token(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mensaje_secreto = "MENSAJE_CONFIDENCIAL_USUARIO_111"
    historial_secreto = "HISTORIAL_CONFIDENCIAL_222"
    reescrita_secreta = "PREGUNTA_REESCRITA_SECRETA_333"
    respuesta_secreta = "RESPUESTA_SECRETA_AGENTE_444 [1]"
    headers = auth_headers("omint")
    token_puro = headers["Authorization"].removeprefix("Bearer ")

    _mock_buscar(monkeypatch, [_resultado(0.92, chunk_id=_CHUNK_ID_1)])

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/reescribir":
            return httpx.Response(200, json={"question": reescrita_secreta})
        return httpx.Response(
            200,
            json=_respuesta_responder_200(answer=respuesta_secreta, chunk_id=_CHUNK_ID_1),
        )

    _mock_agente(monkeypatch, _handler)

    with caplog.at_level(logging.DEBUG):
        resp = client.post(
            "/api/chat",
            headers=headers,
            json={
                "message": mensaje_secreto,
                "history": [{"role": "user", "content": historial_secreto}],
            },
        )

    assert resp.status_code == 200
    registros = [r for r in caplog.records if r.name == "app.api.chat"]
    assert len(registros) == 1
    linea = registros[0].getMessage()
    assert "POST /api/chat" in linea
    assert "clienteId=omint" in linea
    assert "mensajes=2" in linea
    assert "reescrita=true" in linea
    assert "evidencia=1" in linea
    assert "codigo=200" in linea
    assert "duracion_ms=" in linea

    todos_los_logs = "\n".join(r.getMessage() for r in caplog.records)
    for sensible in (
        mensaje_secreto,
        historial_secreto,
        reescrita_secreta,
        respuesta_secreta,
        token_puro,
        _URL_AGENTE_INTERNA,
    ):
        assert sensible not in todos_los_logs


def test_crear_cliente_agente_sync_respeta_timeout_y_sin_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "agente_timeout_segundos", 42.5)
    with crear_cliente_agente_sync() as cliente:
        assert cliente.timeout.read == 42.5
        assert cliente.follow_redirects is False
