"""Tests unitarios del filtro opcional `repos` en POST /api/query (M2-19)."""

import logging
import re
from unittest.mock import MagicMock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

from app.api.consulta import (
    MENSAJE_EVIDENCIA_SUFICIENTE,
    MENSAJE_REPO_DESCONOCIDO,
    MENSAJE_SIN_DOCUMENTOS,
)
from app.config import RepoConfig, settings
from app.services.busqueda import ResultadoBusqueda


@pytest.fixture(autouse=True)
def _config_repos_y_evidencia(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configura repos de prueba (2 activos + 1 inactivo de omint, 1 de demo) y umbral fijo."""
    monkeypatch.setattr(settings, "evidencia_backend", "umbral")
    monkeypatch.setattr(settings, "umbral_evidencia", 0.865)
    monkeypatch.setattr(settings, "evidencia_score_minimo", 0.84)
    monkeypatch.setattr(settings, "evidencia_max_fragmentos", 20)
    monkeypatch.setattr(settings, "evidencia_max_caracteres", 0)
    monkeypatch.setattr(
        settings,
        "repos_por_cliente",
        {
            "omint": [
                RepoConfig(repo="owner/RepoA", rama="main", carpeta="docs", activo=True),
                RepoConfig(repo="owner/RepoB", rama="main", carpeta=None, activo=True),
                RepoConfig(repo="owner/Inactivo", rama="main", carpeta=None, activo=False),
            ],
            "demo": [
                RepoConfig(repo="owner/SoloDemo", rama="main", carpeta=None, activo=True),
            ],
        },
    )


def _mock_buscar(
    monkeypatch: pytest.MonkeyPatch,
    *,
    return_value: list[ResultadoBusqueda] | None = None,
) -> MagicMock:
    """Mockea `buscar_fragmentos` en `app.api.consulta`."""
    mock = MagicMock(return_value=return_value if return_value is not None else [])
    monkeypatch.setattr("app.api.consulta.buscar_fragmentos", mock)
    return mock


def _resultado_github(
    repo: str,
    score: float = 0.91,
    *,
    chunk_id: UUID | None = None,
) -> ResultadoBusqueda:
    return ResultadoBusqueda(
        fragmento=f"Contenido de {repo}",
        score=score,
        document_id=uuid4(),
        filename="guia.md",
        source="github",
        repo=repo,
        path="docs/guia.md",
        pagina=1,
        chunk_index=0,
        chunk_id=chunk_id or uuid4(),
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"question": "¿Cómo registro un débito?", "k": 4},
        {"question": "¿Cómo registro un débito?", "k": 4, "repos": None},
    ],
    ids=["sin_campo_repos", "repos_null"],
)
def test_consulta_sin_filtro_repos_llama_con_none_y_responde_null(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict,
) -> None:
    """Sin `repos` o con `repos: null` se busca sin filtro y la respuesta trae `"repos": null`."""
    mock_buscar = _mock_buscar(monkeypatch, return_value=[])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json=payload,
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["repos"] is None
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
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Cómo registro un débito?", 4, repos=None
    )


def test_consulta_con_un_repo_valido_pasa_filtro_y_devuelve_repos(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con `repos: ["owner/RepoA"]` llama a `buscar_fragmentos` con esa lista y la refleja en la respuesta."""
    mock_buscar = _mock_buscar(
        monkeypatch, return_value=[_resultado_github("owner/RepoA", score=0.92)]
    )

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona A?", "k": 5, "repos": ["owner/RepoA"]},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["repos"] == ["owner/RepoA"]
    assert cuerpo["sufficientEvidence"] is True
    assert cuerpo["message"] == MENSAJE_EVIDENCIA_SUFICIENTE
    assert cuerpo["resultsCount"] == 1
    assert cuerpo["results"][0]["repo"] == "owner/RepoA"
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Cómo funciona A?", 5, repos=["owner/RepoA"]
    )


def test_consulta_normaliza_mayusculas_y_espacios_al_nombre_de_config(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Espacios y mayúsculas distintos se resuelven al nombre exacto de `REPOS_POR_CLIENTE`."""
    mock_buscar = _mock_buscar(monkeypatch, return_value=[])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona A?", "repos": ["  OWNER/repoa  "]},
    )

    assert respuesta.status_code == 200
    assert respuesta.json()["repos"] == ["owner/RepoA"]
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Cómo funciona A?", 20, repos=["owner/RepoA"]
    )


def test_consulta_deduplica_repos_sin_distinguir_mayusculas(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Duplicados con distintas mayúsculas o espacios se pasan una sola vez."""
    mock_buscar = _mock_buscar(monkeypatch, return_value=[])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={
            "question": "¿Cómo funciona A?",
            "repos": ["owner/repoa", "OWNER/REPOA", "  owner/RepoA  "],
        },
    )

    assert respuesta.status_code == 200
    assert respuesta.json()["repos"] == ["owner/RepoA"]
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Cómo funciona A?", 20, repos=["owner/RepoA"]
    )


def test_consulta_con_dos_repos_conserva_el_orden(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dos repos válidos se pasan y devuelven con los nombres de config conservando el orden."""
    mock_buscar = _mock_buscar(monkeypatch, return_value=[])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Qué cambia?", "repos": ["owner/repob", "OWNER/REPOA", "owner/RepoB"]},
    )

    assert respuesta.status_code == 200
    assert respuesta.json()["repos"] == ["owner/RepoB", "owner/RepoA"]
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Qué cambia?", 20, repos=["owner/RepoB", "owner/RepoA"]
    )


@pytest.mark.parametrize(
    "repo_pedido",
    [
        "owner/no-existe",
        "formato-sin-barra",
        "owner/Inactivo",
        "owner/SoloDemo",
    ],
    ids=["inexistente", "sin_formato_owner_nombre", "inactivo", "de_otro_cliente"],
)
def test_consulta_400_unknown_repo_sin_revelar_nombre_ni_buscar(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    repo_pedido: str,
) -> None:
    """Repo inexistente, inactivo o de otro cliente -> 400 UNKNOWN_REPO, sin nombre ni búsqueda."""
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona?", "repos": [repo_pedido]},
    )

    assert respuesta.status_code == 400
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "UNKNOWN_REPO"
    assert cuerpo["mensaje"] == MENSAJE_REPO_DESCONOCIDO
    assert repo_pedido.lower() not in cuerpo["mensaje"].lower()
    mock_buscar.assert_not_called()


def test_consulta_400_todo_o_nada_uno_valido_y_uno_invalido(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si un repo es válido y otro inválido, rechaza toda la consulta con 400 sin buscar."""
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona?", "repos": ["owner/RepoA", "owner/Inactivo"]},
    )

    assert respuesta.status_code == 400
    cuerpo = respuesta.json()
    assert cuerpo == {"error": "UNKNOWN_REPO", "mensaje": MENSAJE_REPO_DESCONOCIDO}
    mock_buscar.assert_not_called()


@pytest.mark.parametrize(
    "repos_invalido",
    [
        [],
        [""],
        ["   \t\n  "],
        ["owner/RepoA", "   "],
        [123],
        [True],
        [None],
        "owner/RepoA",
        123,
        [f"owner/repo-{i}" for i in range(11)],
        ["owner/RepoA"] * 11,
    ],
    ids=[
        "lista_vacia",
        "elemento_vacio",
        "elemento_espacios",
        "segundo_elemento_vacio",
        "elemento_entero",
        "elemento_booleano",
        "elemento_null",
        "string_en_vez_de_lista",
        "entero_en_vez_de_lista",
        "mas_de_10_distintos",
        "mas_de_10_repetidos",
    ],
)
def test_consulta_422_repos_invalido(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    repos_invalido: object,
) -> None:
    """Lista vacía, elementos vacíos o no string, tipo incorrecto o >10 elementos -> 422."""
    mock_buscar = _mock_buscar(monkeypatch)

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona?", "repos": repos_invalido},
    )

    assert respuesta.status_code == 422
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "VALIDATION_ERROR"
    assert "repos" in cuerpo["mensaje"]
    mock_buscar.assert_not_called()


def test_consulta_repo_valido_sin_documentos_devuelve_200_sin_resultados(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repo configurado pero sin documentos sincronizados -> 200 con results=[] y sin_resultados."""
    _mock_buscar(monkeypatch, return_value=[])

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Hay algo en RepoB?", "k": 5, "repos": ["owner/RepoB"]},
    )

    assert respuesta.status_code == 200
    assert respuesta.json() == {
        "question": "¿Hay algo en RepoB?",
        "k": 5,
        "repos": ["owner/RepoB"],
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


def test_consulta_log_con_filtro_repos_muestra_cantidad_sin_nombres_ni_pregunta(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log de 200 con filtro incluye `repos=2` y nunca la pregunta ni los nombres de los repos."""
    pregunta_secreta = "pregunta-privada-repos-42"
    _mock_buscar(monkeypatch, return_value=[_resultado_github("owner/RepoA", score=0.91234)])

    with caplog.at_level(logging.DEBUG):
        respuesta = client.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={
                "question": pregunta_secreta,
                "k": 5,
                "repos": ["owner/RepoA", "owner/RepoB", "OWNER/REPOA"],
            },
        )

    assert respuesta.status_code == 200
    registros = [r for r in caplog.records if r.name == "app.api.consulta"]
    assert len(registros) == 1
    assert registros[0].levelno == logging.INFO
    linea = registros[0].getMessage()
    assert re.fullmatch(
        rf"Consulta POST /api/query clienteId=omint largo_pregunta={len(pregunta_secreta)} "
        r"k=5 repos=2 resultados=1 evidencia=1 desc_duplicado=0 desc_score=0 desc_tope=0 "
        r"mejor_score=0\.9123 evidencia_suficiente=true "
        r"motivo=score_suficiente codigo=200 duracion_ms=\d+\.\d{2}",
        linea,
    ), linea

    todos_los_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert pregunta_secreta not in todos_los_logs
    assert "RepoA" not in todos_los_logs
    assert "RepoB" not in todos_los_logs


def test_consulta_log_400_unknown_repo_en_warning_sin_nombres_ni_pregunta(
    client: TestClient,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log de 400 UNKNOWN_REPO emite WARNING con repos=<n>, resultados=0 y sin nombres ni pregunta."""
    pregunta_secreta = "pregunta-secreta-unknown-repo"
    repo_secreto = "org-secreta/repo-privado"
    mock_buscar = _mock_buscar(monkeypatch)

    with caplog.at_level(logging.DEBUG):
        respuesta = client.post(
            "/api/query",
            headers=auth_headers("omint"),
            json={"question": pregunta_secreta, "k": 3, "repos": [repo_secreto]},
        )

    assert respuesta.status_code == 400
    mock_buscar.assert_not_called()
    registros = [r for r in caplog.records if r.name == "app.api.consulta"]
    assert len(registros) == 1
    assert registros[0].levelno == logging.WARNING
    linea = registros[0].getMessage()
    assert (
        f"Consulta POST /api/query clienteId=omint largo_pregunta={len(pregunta_secreta)} "
        "k=3 repos=1 resultados=0 evidencia=- desc_duplicado=- desc_score=- desc_tope=- "
        "mejor_score=- evidencia_suficiente=- motivo=- codigo=400 duracion_ms="
    ) in linea

    todos_los_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert pregunta_secreta not in todos_los_logs
    assert repo_secreto not in todos_los_logs


def test_consulta_con_repos_evidencia_sale_solo_del_repo_filtrado_y_aplica_seleccion(
    client: TestClient,
    db_falsa: MagicMock,
    auth_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con `repos`, `evidence` se selecciona sobre los fragmentos del repo filtrado."""
    mock_buscar = _mock_buscar(
        monkeypatch,
        return_value=[
            _resultado_github("owner/RepoA", score=0.92),
            _resultado_github("owner/RepoA", score=0.88),  # mismo texto -> duplicado
            ResultadoBusqueda(
                fragmento="Fragmento bajo de RepoA",
                score=0.70,
                document_id=uuid4(),
                filename="otra.md",
                source="github",
                repo="owner/RepoA",
                path="docs/otra.md",
                pagina=1,
                chunk_index=0,
                chunk_id=uuid4(),
            ),
        ],
    )

    respuesta = client.post(
        "/api/query",
        headers=auth_headers("omint"),
        json={"question": "¿Cómo funciona A?", "k": 5, "repos": ["owner/RepoA"]},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["repos"] == ["owner/RepoA"]
    assert cuerpo["resultsCount"] == 3
    assert cuerpo["evidenceCount"] == 1
    assert len(cuerpo["evidence"]) == 1
    assert cuerpo["evidence"][0]["repo"] == "owner/RepoA"
    assert cuerpo["evidence"][0]["score"] == 0.92
    mock_buscar.assert_called_once_with(
        db_falsa, "omint", "¿Cómo funciona A?", 5, repos=["owner/RepoA"]
    )
