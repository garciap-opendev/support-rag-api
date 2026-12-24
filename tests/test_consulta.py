"""Tests unitarios de POST /api/query (M2-06 / M2-10)."""

import logging
import re
from unittest.mock import MagicMock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.api.consulta import (
    MENSAJE_EVIDENCIA_INSUFICIENTE,
    MENSAJE_EVIDENCIA_SUFICIENTE,
    MENSAJE_PREGUNTA_SIN_SENTIDO,
    MENSAJE_SIN_DOCUMENTOS,
    _MENSAJES_POR_MOTIVO,
)
from app.config import Settings, settings
from app.errors import MENSAJE_ERROR_INTERNO
from app.main import app
from app.services.busqueda import ResultadoBusqueda
from app.services.embeddings import EmbeddingError
from app.services.evidencia import MotivoEvidencia


@pytest.fixture(autouse=True)
def _config_evidencia_por_defecto(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fija backend, umbral y selección por defecto para no depender del `.env` local."""
    monkeypatch.setattr(settings, "evidencia_backend", "umbral")
    monkeypatch.setattr(settings, "umbral_evidencia", 0.865)
    monkeypatch.setattr(settings, "evidencia_score_minimo", 0.84)
    monkeypatch.setattr(settings, "evidencia_max_fragmentos", 20)
    monkeypatch.setattr(settings, "evidencia_max_caracteres", 0)


def _resultado(
    score: float,
    *,
    fragmento: str = "Fragmento de manual.",
    filename: str = "manual.pdf",
    chunk_index: int = 0,
    chunk_id: UUID | None = None,
) -> ResultadoBusqueda:
    """Construye un ResultadoBusqueda mínimo con el score indicado."""
    return ResultadoBusqueda(
        fragmento=fragmento,
        score=score,
        document_id=uuid4(),
        filename=filename,
        source="upload",
        repo=None,
        path=None,
        pagina=1,
        chunk_index=chunk_index,
        chunk_id=chunk_id or uuid4(),
    )


def _mock_buscar(
    monkeypatch: pytest.MonkeyPatch,
    *,
    return_value: list[ResultadoBusqueda] | None = None,
    side_effect: Exception | None = None,
) -> MagicMock:
    """Mockea `buscar_fragmentos` en `app.api.consulta`."""
    mock = MagicMock()
    if side_effect is not None:
        mock.side_effect = side_effect
    else:
        mock.return_value = return_value if return_value is not None else []
    monkeypatch.setattr("app.api.consulta.buscar_fragmentos", mock)
    return mock


def test_consulta_200_con_resultados_mapea_camel_case_y_redondea_score(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """200 mapea camelCase, redondea score a 4 decimales, preserva orden y pasa strip/k/cliente."""
    doc_pdf_id = uuid4()
    doc_gh_id = uuid4()
    chunk_pdf_id = uuid4()
    chunk_gh_id = uuid4()
    resultados_servicio = [
        ResultadoBusqueda(
            fragmento="Para registrar un débito ingrese a la pestaña Débitos.",
            score=0.873149,
            document_id=doc_pdf_id,
            filename="Manual_OMINT_Auditor.pdf",
            source="upload",
            repo=None,
            path=None,
            pagina=12,
            chunk_index=31,
            chunk_id=chunk_pdf_id,
        ),
        ResultadoBusqueda(
            fragmento="Verifique el motivo del débito antes de confirmar.",
            score=0.712361,
            document_id=doc_gh_id,
            filename="05-alertas-y-debitos.md",
            source="github",
            repo="garciap-opendev/support-rag-docs",
            path="docs/omint/auditor/05-alertas-y-debitos.md",
            pagina=None,
            chunk_index=4,
            chunk_id=chunk_gh_id,
        ),
    ]
    mock_buscar = _mock_buscar(monkeypatch, return_value=resultados_servicio)

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "  ¿Cómo registro un débito?  ", "k": 3},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert list(cuerpo.keys()) == [
        "question",
        "k",
        "repos",
        "sufficientEvidence",
        "bestScore",
        "threshold",
        "reason",
        "message",
        "resultsCount",
        "results",
        "evidenceCount",
        "evidence",
        "evidenceIds",
    ]
    assert list(cuerpo["results"][0].keys()) == [
        "content",
        "score",
        "documentId",
        "filename",
        "source",
        "repo",
        "path",
        "page",
        "chunkIndex",
        "chunkId",
    ]
    primer_resultado = {
        "content": "Para registrar un débito ingrese a la pestaña Débitos.",
        "score": 0.8731,
        "documentId": str(doc_pdf_id),
        "filename": "Manual_OMINT_Auditor.pdf",
        "source": "upload",
        "repo": None,
        "path": None,
        "page": 12,
        "chunkIndex": 31,
        "chunkId": str(chunk_pdf_id),
    }
    assert cuerpo == {
        "question": "¿Cómo registro un débito?",
        "k": 3,
        "repos": None,
        "sufficientEvidence": True,
        "bestScore": 0.8731,
        "threshold": 0.865,
        "reason": "score_suficiente",
        "message": MENSAJE_EVIDENCIA_SUFICIENTE,
        "resultsCount": 2,
        "results": [
            primer_resultado,
            {
                "content": "Verifique el motivo del débito antes de confirmar.",
                "score": 0.7124,
                "documentId": str(doc_gh_id),
                "filename": "05-alertas-y-debitos.md",
                "source": "github",
                "repo": "garciap-opendev/support-rag-docs",
                "path": "docs/omint/auditor/05-alertas-y-debitos.md",
                "page": None,
                "chunkIndex": 4,
                "chunkId": str(chunk_gh_id),
            },
        ],
        "evidenceCount": 1,
        "evidence": [primer_resultado],
        "evidenceIds": [str(chunk_pdf_id)],
    }
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Cómo registro un débito?", 3, repos=None
    )


def test_consulta_k_por_defecto_es_20(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si no se envía `k`, usa 20 por defecto como techo de candidatos."""
    mock_buscar = _mock_buscar(monkeypatch, return_value=[])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo registro un débito?"},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["k"] == 20
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Cómo registro un débito?", 20, repos=None
    )


def test_consulta_200_sin_resultados(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cliente sin documentos o sin coincidencias devuelve 200 con lista vacía y count 0."""
    _mock_buscar(monkeypatch, return_value=[])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Hay algún manual cargado?", "k": 5},
    )

    assert respuesta.status_code == 200
    assert respuesta.json() == {
        "question": "¿Hay algún manual cargado?",
        "k": 5,
        "repos": None,
        "sufficientEvidence": False,
        "bestScore": None,
        "threshold": 0.865,
        "reason": "sin_resultados",
        "message": MENSAJE_SIN_DOCUMENTOS,
        "resultsCount": 0,
        "results": [],
        "evidenceCount": 0,
        "evidence": [],
        "evidenceIds": [],
    }


def test_consulta_evidencia_insuficiente_devuelve_todos_los_resultados(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Mejor score debajo del umbral -> sufficientEvidence=false y results completos sin filtrar."""
    pregunta = "¿Quién ganó el mundial de fútbol 2022?"
    resultados_mock = [
        _resultado(0.81234, fragmento="Primer fragmento revisado.", chunk_index=0),
        _resultado(0.75126, fragmento="Segundo fragmento revisado.", chunk_index=1),
    ]
    _mock_buscar(monkeypatch, return_value=resultados_mock)

    with caplog.at_level(logging.INFO, logger="app.api.consulta"):
        respuesta = client.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={"question": pregunta, "k": 5},
        )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is False
    assert cuerpo["bestScore"] == 0.8123
    assert cuerpo["threshold"] == 0.865
    assert cuerpo["reason"] == "score_bajo_umbral"
    assert cuerpo["message"] == MENSAJE_EVIDENCIA_INSUFICIENTE
    assert cuerpo["resultsCount"] == 2
    assert len(cuerpo["results"]) == 2
    assert [r["content"] for r in cuerpo["results"]] == [
        "Primer fragmento revisado.",
        "Segundo fragmento revisado.",
    ]

    registros = [r for r in caplog.records if r.name == "app.api.consulta"]
    assert len(registros) == 1
    linea = registros[0].getMessage()
    assert "evidencia_suficiente=false motivo=score_bajo_umbral" in linea
    assert pregunta not in linea


def test_consulta_score_exactamente_igual_al_umbral_es_suficiente(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Score exactamente igual al umbral cuenta como evidencia suficiente."""
    _mock_buscar(monkeypatch, return_value=[_resultado(0.865)])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo apruebo una orden?", "k": 5},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is True
    assert cuerpo["bestScore"] == 0.865
    assert cuerpo["threshold"] == 0.865
    assert cuerpo["reason"] == "score_suficiente"
    assert cuerpo["message"] == MENSAJE_EVIDENCIA_SUFICIENTE


def test_consulta_resultados_desordenados_toma_el_maximo_score(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si el servicio devuelve scores desordenados, bestScore y la decisión usan el máximo."""
    _mock_buscar(
        monkeypatch,
        return_value=[
            _resultado(0.71001, chunk_index=0),
            _resultado(0.91284, chunk_index=1),
            _resultado(0.82003, chunk_index=2),
        ],
    )

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Qué indicadores muestra el tablero?", "k": 3},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is True
    assert cuerpo["bestScore"] == 0.9128
    assert cuerpo["reason"] == "score_suficiente"
    assert cuerpo["resultsCount"] == 3


def test_consulta_backend_desactivado_con_y_sin_resultados(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con EVIDENCIA_BACKEND=desactivado, threshold=null y suficiente=true si hay resultados."""
    monkeypatch.setattr(settings, "evidencia_backend", "desactivado")
    _mock_buscar(monkeypatch, return_value=[_resultado(0.21346)])

    resp_con = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo registro un débito?", "k": 5},
    )

    assert resp_con.status_code == 200
    cuerpo_con = resp_con.json()
    assert cuerpo_con["sufficientEvidence"] is True
    assert cuerpo_con["bestScore"] == 0.2135
    assert cuerpo_con["threshold"] is None
    assert cuerpo_con["reason"] == "evaluacion_desactivada"
    assert cuerpo_con["message"] == MENSAJE_EVIDENCIA_SUFICIENTE
    assert cuerpo_con["resultsCount"] == 1

    _mock_buscar(monkeypatch, return_value=[])
    resp_sin = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo registro un débito?", "k": 5},
    )

    assert resp_sin.status_code == 200
    cuerpo_sin = resp_sin.json()
    assert cuerpo_sin["sufficientEvidence"] is False
    assert cuerpo_sin["bestScore"] is None
    assert cuerpo_sin["threshold"] is None
    assert cuerpo_sin["reason"] == "sin_resultados"
    assert cuerpo_sin["message"] == MENSAJE_SIN_DOCUMENTOS
    assert cuerpo_sin["resultsCount"] == 0


def test_consulta_respeta_cambio_de_umbral_por_monkeypatch(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cambiar settings.umbral_evidencia impacta de inmediato porque no se cachea el evaluador."""
    monkeypatch.setattr(settings, "umbral_evidencia", 0.95)
    _mock_buscar(monkeypatch, return_value=[_resultado(0.91234)])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo registro un débito?", "k": 5},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is False
    assert cuerpo["bestScore"] == 0.9123
    assert cuerpo["threshold"] == 0.95
    assert cuerpo["reason"] == "score_bajo_umbral"
    assert cuerpo["message"] == MENSAJE_EVIDENCIA_INSUFICIENTE


def test_consulta_decision_usa_score_sin_redondear_caso_borde(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """0.86496 se redondea a 0.865 en bestScore pero la decisión usa el valor real (< 0.865)."""
    _mock_buscar(monkeypatch, return_value=[_resultado(0.86496)])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo anulo una autorización?", "k": 5},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["bestScore"] == 0.865
    assert cuerpo["results"][0]["score"] == 0.865
    assert cuerpo["threshold"] == 0.865
    assert cuerpo["sufficientEvidence"] is False
    assert cuerpo["reason"] == "score_bajo_umbral"
    assert cuerpo["message"] == MENSAJE_EVIDENCIA_INSUFICIENTE


def test_consulta_sin_token_401_token_missing(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin header Authorization -> 401 TOKEN_MISSING con WWW-Authenticate y sin llamar al servicio."""
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post("/api/query", json={"question": "¿Cómo registro un débito?"})

    assert respuesta.status_code == 401
    assert respuesta.headers.get("www-authenticate") == "Bearer"
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "TOKEN_MISSING"
    mock_buscar.assert_not_called()


def test_consulta_sin_token_con_campos_invalidos_da_401_no_422(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin token y con JSON de campos inválidos (`k=0`, sin `question`) -> 401, no 422."""
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post("/api/query", json={"k": 0})

    assert respuesta.status_code == 401
    assert respuesta.headers.get("www-authenticate") == "Bearer"
    assert respuesta.json()["error"] == "TOKEN_MISSING"
    mock_buscar.assert_not_called()


def test_consulta_sin_token_con_body_no_json_da_422(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Body que no es JSON válido falla al parsear en FastAPI antes de las dependencias -> 422."""
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post(
        "/api/query",
        content=b"no-es-json",
        headers={"Content-Type": "application/json"},
    )

    assert respuesta.status_code == 422
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "VALIDATION_ERROR"
    mock_buscar.assert_not_called()


def test_consulta_cliente_inexistente_400_unknown_client(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Token con clienteId inexistente o inactivo -> 400 UNKNOWN_CLIENT y no llama al servicio."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = None
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("no-existe"),
        json={"question": "¿Cómo registro un débito?"},
    )

    assert respuesta.status_code == 400
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "UNKNOWN_CLIENT"
    mock_buscar.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"question": ""},
        {"question": "   \n\t  "},
        {"question": 123},
        {"question": True},
    ],
    ids=["falta_question", "vacio", "solo_espacios", "entero", "booleano"],
)
def test_consulta_422_question_invalida(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict,
) -> None:
    """`question` ausente, vacío, solo espacios o no string -> 422 VALIDATION_ERROR."""
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post("/api/query", headers=auth_headers("omint"), json=payload)

    assert respuesta.status_code == 422
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "VALIDATION_ERROR"
    assert "'question'" in cuerpo["mensaje"]
    mock_buscar.assert_not_called()


@pytest.mark.parametrize(
    "k_invalido",
    [0, 21, -1, 1.5, "5", True],
    ids=["cero", "veintiuno", "negativo", "decimal", "string", "booleano"],
)
def test_consulta_422_k_invalido(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    k_invalido: object,
) -> None:
    """`k` fuera de [1, 20], decimal, string o booleano -> 422 VALIDATION_ERROR."""
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo registro un débito?", "k": k_invalido},
    )

    assert respuesta.status_code == 422
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "VALIDATION_ERROR"
    assert "'k'" in cuerpo["mensaje"]
    mock_buscar.assert_not_called()


def test_consulta_422_campo_extra_rechazado(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Campos extra en el body se rechazan con 422 (`extra="forbid"`)."""
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo registro un débito?", "campoExtra": "valor"},
    )

    assert respuesta.status_code == 422
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "VALIDATION_ERROR"
    assert "'campoExtra'" in cuerpo["mensaje"]
    mock_buscar.assert_not_called()


def test_consulta_422_body_no_json_con_token(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Body que no es JSON válido con token válido -> 422 VALIDATION_ERROR."""
    mock_buscar = _mock_buscar(monkeypatch)

    headers = {**auth_headers("omint"), "Content-Type": "application/json"}
    respuesta = client.post("/api/query", headers=headers, content=b"{malformado")

    assert respuesta.status_code == 422
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "VALIDATION_ERROR"
    mock_buscar.assert_not_called()


def test_consulta_400_query_too_long_y_exacto_en_limite_200(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Largo tras `strip()` > MAX_QUERY_CHARS -> 400 QUERY_TOO_LONG; exactamente igual -> 200."""
    monkeypatch.setattr(settings, "max_query_chars", 10)
    mock_buscar = _mock_buscar(monkeypatch, return_value=[])

    respuesta_larga = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "  " + ("a" * 11) + "  "},
    )

    assert respuesta_larga.status_code == 400
    cuerpo = respuesta_larga.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "QUERY_TOO_LONG"
    assert "10" in cuerpo["mensaje"]
    mock_buscar.assert_not_called()

    respuesta_justa = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "  " + ("a" * 10) + "  "},
    )

    assert respuesta_justa.status_code == 200
    assert respuesta_justa.json()["question"] == "a" * 10
    mock_buscar.assert_called_once_with(db_falsa, "omint", "a" * 10, 20, repos=None)


def test_consulta_get_405_method_not_allowed(client: TestClient) -> None:
    """GET /api/query no está permitido (para evitar preguntas en URL/logs) -> 405."""
    respuesta = client.get("/api/query")

    assert respuesta.status_code == 405
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "METHOD_NOT_ALLOWED"
    assert "POST" in respuesta.headers.get("allow", "")


def test_consulta_embedding_error_devuelve_500_generico(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Si falla `embed_query` (`EmbeddingError`), responde 500 genérico y registra traceback."""
    detalle_interno = "fallo interno del modelo intfloat/multilingual-e5-small"
    _mock_buscar(monkeypatch, side_effect=EmbeddingError(detalle_interno))
    cliente_500 = TestClient(app, raise_server_exceptions=False)

    with caplog.at_level(logging.ERROR, logger="app.errors"):
        respuesta = cliente_500.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={"question": "¿Cómo registro un débito?"},
        )

    assert respuesta.status_code == 500
    cuerpo = respuesta.json()
    assert cuerpo == {"error": "INTERNAL_ERROR", "mensaje": MENSAJE_ERROR_INTERNO}
    assert detalle_interno not in respuesta.text
    registros = [r for r in caplog.records if r.name == "app.errors"]
    assert registros
    assert registros[0].exc_info is not None
    assert detalle_interno in str(registros[0].exc_info[1])


def test_consulta_log_200_sin_texto_de_pregunta(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Emite una línea INFO en `app.api.consulta` con métricas y sin el texto de la pregunta."""
    pregunta_secreta = "pregunta-confidencial-de-afiliado-98765"
    chunk_log_id = uuid4()
    _mock_buscar(
        monkeypatch,
        return_value=[
            ResultadoBusqueda(
                fragmento="Fragmento de manual.",
                score=0.87314,
                document_id=uuid4(),
                filename="manual.pdf",
                source="upload",
                repo=None,
                path=None,
                pagina=1,
                chunk_index=0,
                chunk_id=chunk_log_id,
            )
        ],
    )

    with caplog.at_level(logging.DEBUG):
        respuesta = client.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={"question": f"  {pregunta_secreta}  ", "k": 5},
        )

    assert respuesta.status_code == 200
    registros_consulta = [r for r in caplog.records if r.name == "app.api.consulta"]
    assert len(registros_consulta) == 1
    registro = registros_consulta[0]
    assert registro.levelno == logging.INFO
    linea = registro.getMessage()
    assert re.fullmatch(
        rf"Consulta POST /api/query clienteId=omint largo_pregunta={len(pregunta_secreta)} "
        r"k=5 repos=- resultados=1 evidencia=1 desc_duplicado=0 desc_score=0 desc_tope=0 "
        r"mejor_score=0\.8731 evidencia_suficiente=true "
        r"motivo=score_suficiente codigo=200 duracion_ms=\d+\.\d{2}",
        linea,
    ), linea

    todos_los_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert pregunta_secreta not in todos_los_logs
    assert str(chunk_log_id) not in todos_los_logs


def test_consulta_log_200_sin_resultados_usa_guion_en_mejor_score(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Cuando no hay resultados, `mejor_score=-` y `resultados=0` en nivel INFO."""
    _mock_buscar(monkeypatch, return_value=[])

    with caplog.at_level(logging.INFO, logger="app.api.consulta"):
        respuesta = client.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={"question": "¿Algo?", "k": 3},
        )

    assert respuesta.status_code == 200
    registros = [r for r in caplog.records if r.name == "app.api.consulta"]
    assert len(registros) == 1
    assert registros[0].levelno == logging.INFO
    assert (
        "Consulta POST /api/query clienteId=omint largo_pregunta=6 "
        "k=3 repos=- resultados=0 evidencia=0 desc_duplicado=0 desc_score=0 desc_tope=0 "
        "mejor_score=- evidencia_suficiente=false "
        "motivo=sin_resultados codigo=200 duracion_ms="
    ) in registros[0].getMessage()


def test_consulta_log_400_query_too_long_en_warning_sin_texto(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """400 QUERY_TOO_LONG emite línea WARNING sin incluir el texto de la pregunta."""
    monkeypatch.setattr(settings, "max_query_chars", 10)
    mock_evaluador = MagicMock()
    monkeypatch.setattr("app.api.consulta.get_evaluador_evidencia", mock_evaluador)
    pregunta_larga = "secreto-largo-12345"

    with caplog.at_level(logging.DEBUG):
        respuesta = client.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={"question": pregunta_larga, "k": 4},
        )

    assert respuesta.status_code == 400
    mock_evaluador.assert_not_called()
    registros = [r for r in caplog.records if r.name == "app.api.consulta"]
    assert len(registros) == 1
    assert registros[0].levelno == logging.WARNING
    assert (
        f"Consulta POST /api/query clienteId=omint largo_pregunta={len(pregunta_larga)} "
        "k=4 repos=- resultados=0 evidencia=- desc_duplicado=- desc_score=- desc_tope=- "
        "mejor_score=- evidencia_suficiente=- motivo=- codigo=400 duracion_ms="
    ) in registros[0].getMessage()

    todos_los_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert pregunta_larga not in todos_los_logs


def test_max_query_chars_por_defecto_y_desde_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MAX_QUERY_CHARS vale 1000 por defecto y se puede configurar por variable de entorno."""
    monkeypatch.delenv("MAX_QUERY_CHARS", raising=False)
    assert Settings(_env_file=None).max_query_chars == 1000

    monkeypatch.setenv("MAX_QUERY_CHARS", "500")
    assert Settings(_env_file=None).max_query_chars == 500


@pytest.mark.parametrize("valor", ["0", "-1"])
def test_max_query_chars_no_positivo_falla(
    monkeypatch: pytest.MonkeyPatch, valor: str
) -> None:
    """MAX_QUERY_CHARS debe ser > 0: con 0 o negativo, instanciar Settings falla."""
    monkeypatch.setenv("MAX_QUERY_CHARS", valor)
    with pytest.raises(ValidationError, match="max_query_chars"):
        Settings(_env_file=None)


# --- Selección de evidencia en POST /api/query (MS1) -------------------------------------


def test_consulta_evidencia_suficiente_filtra_duplicados_score_y_tope_sin_cambiar_results(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Con evidencia suficiente, `evidence` aplica filtros y `results` conserva todos los candidatos."""
    monkeypatch.setattr(settings, "evidencia_score_minimo", 0.84)
    monkeypatch.setattr(settings, "evidencia_max_fragmentos", 2)
    monkeypatch.setattr(settings, "evidencia_max_caracteres", 0)
    pregunta_secreta = "pregunta-secreta-ms1-54321"
    fragmentos_mock = [
        _resultado(0.95124, fragmento="Contenido confidencial principal.", chunk_index=0),
        _resultado(0.91000, fragmento="  CONTENIDO confidencial\nprincipal.  ", chunk_index=1),
        _resultado(0.89236, fragmento="Segundo fragmento válido.", chunk_index=2),
        _resultado(0.86500, fragmento="Tercer fragmento recortado por tope.", chunk_index=3),
        _resultado(0.75000, fragmento="Cuarto fragmento bajo score.", chunk_index=4),
    ]
    _mock_buscar(monkeypatch, return_value=fragmentos_mock)

    with caplog.at_level(logging.DEBUG):
        respuesta = client.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={"question": pregunta_secreta, "k": 5},
        )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is True
    assert cuerpo["resultsCount"] == 5
    assert len(cuerpo["results"]) == 5
    assert cuerpo["evidenceCount"] == 2
    assert [item["content"] for item in cuerpo["evidence"]] == [
        "Contenido confidencial principal.",
        "Segundo fragmento válido.",
    ]
    assert [item["score"] for item in cuerpo["evidence"]] == [0.9512, 0.8924]

    registros = [r for r in caplog.records if r.name == "app.api.consulta"]
    assert len(registros) == 1
    linea = registros[0].getMessage()
    assert "resultados=5 evidencia=2 desc_duplicado=1 desc_score=1 desc_tope=1 " in linea

    todos_los_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert pregunta_secreta not in todos_los_logs
    for item in fragmentos_mock:
        assert item.fragmento.strip() not in todos_los_logs
        assert str(item.chunk_id) not in todos_los_logs


def test_consulta_evidencia_insuficiente_devuelve_evidence_vacia_y_descartes_en_cero(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Con `sufficientEvidence=false`, `evidence` queda vacía, no corre selección y descartes van en 0."""
    mock_seleccion = MagicMock()
    monkeypatch.setattr("app.api.consulta.seleccionar_evidencia_con_config", mock_seleccion)
    _mock_buscar(
        monkeypatch,
        return_value=[
            _resultado(0.85, fragmento="Sobre mínimo pero bajo umbral.", chunk_index=0),
            _resultado(0.72, fragmento="Bajo ambos.", chunk_index=1),
        ],
    )

    with caplog.at_level(logging.INFO, logger="app.api.consulta"):
        respuesta = client.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={"question": "¿Algo fuera de tema?", "k": 5},
        )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is False
    assert cuerpo["resultsCount"] == 2
    assert len(cuerpo["results"]) == 2
    assert cuerpo["evidenceCount"] == 0
    assert cuerpo["evidence"] == []
    mock_seleccion.assert_not_called()

    registros = [r for r in caplog.records if r.name == "app.api.consulta"]
    assert len(registros) == 1
    assert (
        "resultados=2 evidencia=0 desc_duplicado=0 desc_score=0 desc_tope=0 "
        in registros[0].getMessage()
    )


def test_consulta_backend_desactivado_aplica_seleccion_de_evidencia(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con EVIDENCIA_BACKEND=desactivado, la selección de evidencia se aplica igual."""
    monkeypatch.setattr(settings, "evidencia_backend", "desactivado")
    monkeypatch.setattr(settings, "evidencia_score_minimo", 0.50)
    _mock_buscar(
        monkeypatch,
        return_value=[
            _resultado(0.70, fragmento="Fragmento repetido.", chunk_index=0),
            _resultado(0.60, fragmento="  fragmento   REPETIDO. ", chunk_index=1),
            _resultado(0.30, fragmento="Fragmento muy bajo.", chunk_index=2),
        ],
    )

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo consulto el estado?", "k": 5},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is True
    assert cuerpo["reason"] == "evaluacion_desactivada"
    assert cuerpo["resultsCount"] == 3
    assert cuerpo["evidenceCount"] == 1
    assert [item["content"] for item in cuerpo["evidence"]] == ["Fragmento repetido."]


# --- Filtros de preguntas sin sentido y chequeo léxico en POST /api/query ----------------


def test_consulta_mensajes_por_motivo_cubre_todos_los_motivos() -> None:
    """Todos los valores de MotivoEvidencia tienen mensaje definido en _MENSAJES_POR_MOTIVO."""
    for motivo in MotivoEvidencia:
        mensaje = _MENSAJES_POR_MOTIVO[motivo]
        assert isinstance(mensaje, str) and mensaje.strip()


def test_consulta_pregunta_sin_sentido_rechaza_y_loguea_motivo_sin_texto(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Pregunta basura con fragmento 0.87 -> 200 sin evidencia, motivo pregunta_sin_sentido y log seguro."""
    monkeypatch.setattr(settings, "filtro_sin_sentido", True)
    monkeypatch.setattr(settings, "filtro_lexico", True)
    pregunta_basura = "asca dwefgh6h .pñ.p 123'12l'0xlasxp´ñ{ .{.{ñ,{ñ,ñ"
    fragmento_pie = "Manual de usuario · versión 3.0 · 17/11/2026 10 / 17"
    _mock_buscar(monkeypatch, return_value=[_resultado(0.87, fragmento=fragmento_pie)])

    with caplog.at_level(logging.DEBUG):
        respuesta = client.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={"question": pregunta_basura, "k": 5},
        )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is False
    assert cuerpo["reason"] == "pregunta_sin_sentido"
    assert cuerpo["message"] == MENSAJE_PREGUNTA_SIN_SENTIDO
    assert cuerpo["evidence"] == []
    assert cuerpo["evidenceCount"] == 0
    assert cuerpo["resultsCount"] == 1
    assert cuerpo["results"][0]["content"] == fragmento_pie
    assert cuerpo["bestScore"] == 0.87
    assert cuerpo["threshold"] == 0.865

    registros = [r for r in caplog.records if r.name == "app.api.consulta"]
    assert len(registros) == 1
    linea = registros[0].getMessage()
    assert "evidencia_suficiente=false motivo=pregunta_sin_sentido" in linea
    todos_los_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert pregunta_basura not in todos_los_logs


def test_consulta_pregunta_valida_sin_coincidencia_lexica_rechaza(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pregunta válida sin palabras en común con fragmento 0.87 -> sin_coincidencia_lexica."""
    monkeypatch.setattr(settings, "filtro_sin_sentido", True)
    monkeypatch.setattr(settings, "filtro_lexico", True)
    _mock_buscar(
        monkeypatch,
        return_value=[_resultado(0.87, fragmento="Manual de usuario · versión 3.0 · 17/11/2026")],
    )

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "mesa bicicleta lámpara empanada", "k": 5},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is False
    assert cuerpo["reason"] == "sin_coincidencia_lexica"
    assert cuerpo["message"] == MENSAJE_EVIDENCIA_INSUFICIENTE
    assert cuerpo["evidence"] == []
    assert cuerpo["evidenceCount"] == 0
    assert cuerpo["resultsCount"] == 1
    assert cuerpo["bestScore"] == 0.87
    assert cuerpo["threshold"] == 0.865


def test_consulta_pregunta_valida_con_coincidencia_lexica_da_score_suficiente(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con filtros encendidos, una pregunta válida con coincidencia léxica mantiene score_suficiente."""
    monkeypatch.setattr(settings, "filtro_sin_sentido", True)
    monkeypatch.setattr(settings, "filtro_lexico", True)
    _mock_buscar(
        monkeypatch,
        return_value=[
            _resultado(0.87, fragmento="En el bloque Débitos elegí el motivo y confirmá.")
        ],
    )

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo cargo un débito?", "k": 5},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is True
    assert cuerpo["reason"] == "score_suficiente"
    assert cuerpo["message"] == MENSAJE_EVIDENCIA_SUFICIENTE
    assert cuerpo["evidenceCount"] == 1


# --- Identificadores de fragmentos (chunkId y evidenceIds) -------------------------------


def test_consulta_chunk_id_y_evidence_ids_coinciden_con_fragmentos_y_orden(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cada ítem de results y evidence expone chunkId y evidenceIds refleja el orden de evidence."""
    id_primero = uuid4()
    id_segundo = uuid4()
    id_bajo_score = uuid4()
    _mock_buscar(
        monkeypatch,
        return_value=[
            _resultado(
                0.9312,
                fragmento="Primer fragmento sobre débitos.",
                chunk_index=0,
                chunk_id=id_primero,
            ),
            _resultado(
                0.8840,
                fragmento="Segundo fragmento complementario sobre débitos.",
                chunk_index=1,
                chunk_id=id_segundo,
            ),
            _resultado(
                0.7610,
                fragmento="Tercer fragmento con score menor al mínimo de evidencia.",
                chunk_index=2,
                chunk_id=id_bajo_score,
            ),
        ],
    )

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo cargo débitos?", "k": 5},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert [item["chunkId"] for item in cuerpo["results"]] == [
        str(id_primero),
        str(id_segundo),
        str(id_bajo_score),
    ]
    assert [item["chunkId"] for item in cuerpo["evidence"]] == [
        str(id_primero),
        str(id_segundo),
    ]
    assert cuerpo["evidenceIds"] == [item["chunkId"] for item in cuerpo["evidence"]]
    assert len(cuerpo["evidenceIds"]) == cuerpo["evidenceCount"] == 2


@pytest.mark.parametrize(
    ("motivo_esperado", "pregunta", "tiene_fragmento"),
    [
        ("score_bajo_umbral", "¿Quién ganó el mundial de fútbol?", True),
        (
            "pregunta_sin_sentido",
            "asca dwefgh6h .pñ.p 123'12l'0xlasxp´ñ{ .{.{ñ,{ñ,ñ",
            True,
        ),
        ("sin_coincidencia_lexica", "mesa bicicleta lámpara empanada", True),
        ("sin_resultados", "¿Cómo registro un débito?", False),
    ],
    ids=[
        "score_bajo_umbral",
        "pregunta_sin_sentido",
        "sin_coincidencia_lexica",
        "sin_resultados",
    ],
)
def test_consulta_evidencia_insuficiente_devuelve_evidence_ids_vacio(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    motivo_esperado: str,
    pregunta: str,
    tiene_fragmento: bool,
) -> None:
    """Cuando la evidencia no alcanza por cualquier motivo, evidenceIds siempre queda vacío."""
    monkeypatch.setattr(settings, "filtro_sin_sentido", True)
    monkeypatch.setattr(settings, "filtro_lexico", True)
    id_candidato = uuid4()
    if not tiene_fragmento:
        fragmentos = []
    elif motivo_esperado == "score_bajo_umbral":
        fragmentos = [
            _resultado(
                0.81,
                fragmento="Fragmento bajo umbral.",
                chunk_id=id_candidato,
            )
        ]
    else:
        fragmentos = [
            _resultado(
                0.88,
                fragmento="Manual de usuario · versión 3.0 · 17/11/2026",
                chunk_id=id_candidato,
            )
        ]
    _mock_buscar(monkeypatch, return_value=fragmentos)

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": pregunta, "k": 5},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is False
    assert cuerpo["reason"] == motivo_esperado
    assert cuerpo["evidence"] == []
    assert cuerpo["evidenceCount"] == 0
    assert cuerpo["evidenceIds"] == []
    if tiene_fragmento:
        assert [item["chunkId"] for item in cuerpo["results"]] == [str(id_candidato)]


def test_consulta_fragmentos_duplicados_excluye_chunk_id_descartado_de_evidence_ids(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si un fragmento duplicado se descarta de evidence, su chunkId no entra en evidenceIds."""
    id_principal = uuid4()
    id_duplicado = uuid4()
    id_otro = uuid4()
    _mock_buscar(
        monkeypatch,
        return_value=[
            _resultado(
                0.94,
                fragmento="En el bloque Débitos elegí el motivo y confirmá.",
                chunk_index=0,
                chunk_id=id_principal,
            ),
            _resultado(
                0.90,
                fragmento="  en el bloque   DÉBITOS\nelegí el motivo y confirmá. ",
                chunk_index=1,
                chunk_id=id_duplicado,
            ),
            _resultado(
                0.87,
                fragmento="Podés adjuntar respaldos de hasta 10 MB en el débito.",
                chunk_index=2,
                chunk_id=id_otro,
            ),
        ],
    )

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo cargo un débito?", "k": 5},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["sufficientEvidence"] is True
    assert [item["chunkId"] for item in cuerpo["results"]] == [
        str(id_principal),
        str(id_duplicado),
        str(id_otro),
    ]
    assert cuerpo["evidenceCount"] == 2
    assert cuerpo["evidenceIds"] == [str(id_principal), str(id_otro)]
    assert str(id_duplicado) not in cuerpo["evidenceIds"]
