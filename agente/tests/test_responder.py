"""Pruebas integrales del endpoint `GET /health` y `POST /responder` con backends `fake`."""

import logging
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from fragmentos import (
    Fragmento,
    FragmentosNoDisponiblesError,
    LectorFragmentosFake,
)
from llm import ClienteLLMFake, LLMNoDisponibleError, LLMRateLimitedError
from main import (
    app,
    cargar_prompt_soporte,
    obtener_cliente_llm,
    obtener_lector_fragmentos,
)
from helpers import crear_token_jwt

ID_1 = UUID("11111111-1111-1111-1111-111111111111")
ID_2 = UUID("22222222-2222-2222-2222-222222222222")
ID_3 = UUID("33333333-3333-3333-3333-333333333333")


def _headers(cliente_id: str = "cliente-a") -> dict[str, str]:
    return {"Authorization": f"Bearer {crear_token_jwt(cliente_id=cliente_id)}"}


def _frag(
    uid: UUID,
    *,
    content: str = "Contenido reservado del fragmento.",
    filename: str = "Manual.pdf",
    page: int | None = 2,
    source: str = "upload",
    repo: str | None = None,
    path: str | None = None,
) -> Fragmento:
    return Fragmento(
        chunk_id=uid,
        content=content,
        page_number=page,
        chunk_index=0,
        filename=filename,
        source=source,
        repo=repo,
        path=path,
    )


def test_health_sin_auth_y_sin_llamar_backends(
    client: TestClient,
    llm_fake: ClienteLLMFake,
) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert len(llm_fake.llamadas) == 0


@pytest.mark.parametrize("pregunta_vacia", ["", "   ", "\n\t  "])
def test_pregunta_vacia_responde_400_bad_request(
    client: TestClient, pregunta_vacia: str
) -> None:
    resp = client.post(
        "/responder",
        json={"question": pregunta_vacia, "evidenceIds": []},
        headers=_headers(),
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "BAD_REQUEST"


def test_pregunta_larga_responde_400_query_too_long(client: TestClient) -> None:
    resp = client.post(
        "/responder",
        json={"question": "a" * 1001, "evidenceIds": []},
        headers=_headers(),
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "QUERY_TOO_LONG"


def test_uuid_invalido_responde_400_sin_repetir_valores(client: TestClient) -> None:
    valor_malo_1 = "valor-invalido-secreto-1"
    valor_malo_2 = "valor-invalido-secreto-2"
    resp = client.post(
        "/responder",
        json={
            "question": "¿Cómo funciona?",
            "evidenceIds": [str(ID_1), valor_malo_1, valor_malo_2],
        },
        headers=_headers(),
    )
    assert resp.status_code == 400
    cuerpo = resp.json()
    assert cuerpo["error"] == "INVALID_EVIDENCE_IDS"
    assert "2" in cuerpo["mensaje"]
    assert valor_malo_1 not in cuerpo["mensaje"]
    assert valor_malo_2 not in cuerpo["mensaje"]


def test_mas_de_20_ids_unicos_responde_400_too_many_evidence_ids(
    client: TestClient,
) -> None:
    ids = [f"00000000-0000-0000-0000-{i:012d}" for i in range(1, 22)]
    resp = client.post(
        "/responder",
        json={"question": "¿Cómo funciona?", "evidenceIds": ids},
        headers=_headers(),
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "TOO_MANY_EVIDENCE_IDS"


def test_ids_repetidos_se_cuentan_una_sola_vez(
    client: TestClient,
    lector_fake: LectorFragmentosFake,
    llm_fake: ClienteLLMFake,
) -> None:
    lector_fake.agregar("cliente-a", _frag(ID_1, content="Paso único."))
    # 25 elementos en la lista, pero solo 1 UUID único: no debe superar el tope de 20.
    resp = client.post(
        "/responder",
        json={"question": "¿Qué hago?", "evidenceIds": [str(ID_1)] * 25},
        headers=_headers("cliente-a"),
    )
    assert resp.status_code == 200
    cuerpo = resp.json()
    assert cuerpo["fragmentsRequested"] == 1
    assert cuerpo["fragmentsRead"] == 1
    assert len(llm_fake.llamadas) == 1


def test_sin_evidencia_lista_vacia_no_llama_al_llm(
    client: TestClient,
    llm_fake: ClienteLLMFake,
) -> None:
    resp = client.post(
        "/responder",
        json={"question": "¿Cómo activo la cuenta?", "evidenceIds": []},
        headers=_headers("cliente-a"),
    )
    assert resp.status_code == 200
    cuerpo = resp.json()
    assert cuerpo["sufficientEvidence"] is False
    assert (
        cuerpo["answer"]
        == "No encontramos información suficiente en la documentación para responder esta consulta."
    )
    assert cuerpo["citations"] == []
    assert cuerpo["inventedCitations"] == []
    assert cuerpo["fragmentsRequested"] == 0
    assert cuerpo["fragmentsRead"] == 0
    assert cuerpo["model"] is None
    assert len(llm_fake.llamadas) == 0


def test_aislamiento_multicliente_nunca_lee_fragmentos_de_otro_cliente(
    client: TestClient,
    lector_fake: LectorFragmentosFake,
    llm_fake: ClienteLLMFake,
) -> None:
    lector_fake.agregar(
        "cliente-a", _frag(ID_1, content="Texto exclusivo de cliente A.")
    )
    lector_fake.agregar(
        "cliente-b", _frag(ID_2, content="Texto confidencial de cliente B.")
    )

    # Cliente A pide solo el ID de Cliente B -> sin evidencia y sin llamar al LLM.
    resp_ajeno = client.post(
        "/responder",
        json={"question": "¿Qué dice?", "evidenceIds": [str(ID_2)]},
        headers=_headers("cliente-a"),
    )
    assert resp_ajeno.status_code == 200
    cuerpo_ajeno = resp_ajeno.json()
    assert cuerpo_ajeno["sufficientEvidence"] is False
    assert cuerpo_ajeno["fragmentsRequested"] == 1
    assert cuerpo_ajeno["fragmentsRead"] == 0
    assert cuerpo_ajeno["model"] is None
    assert len(llm_fake.llamadas) == 0

    # Cliente A manda [ID_2 (de B), ID_1 (propio)] -> solo llega ID_1 al LLM.
    resp_mixto = client.post(
        "/responder",
        json={"question": "¿Qué dice?", "evidenceIds": [str(ID_2), str(ID_1)]},
        headers=_headers("cliente-a"),
    )
    assert resp_mixto.status_code == 200
    cuerpo_mixto = resp_mixto.json()
    assert cuerpo_mixto["fragmentsRequested"] == 2
    assert cuerpo_mixto["fragmentsRead"] == 1
    assert len(llm_fake.llamadas) == 1
    mensaje_enviado = llm_fake.llamadas[0]["user_message"]
    assert "Texto exclusivo de cliente A." in mensaje_enviado
    assert "Texto confidencial de cliente B." not in mensaje_enviado


def test_orden_de_fragmentos_y_armado_de_citas_e_inventadas(
    client: TestClient,
    lector_fake: LectorFragmentosFake,
    llm_fake: ClienteLLMFake,
) -> None:
    lector_fake.agregar(
        "cliente-a",
        _frag(ID_1, content="Contenido primero", filename="Uno.pdf", page=1),
    )
    lector_fake.agregar(
        "cliente-a",
        _frag(
            ID_2,
            content="Contenido segundo",
            filename="faq.md",
            page=4,
            source="github",
            repo="owner/nombre",
            path="docs/faq.md",
        ),
    )
    lector_fake.agregar(
        "cliente-a",
        _frag(ID_3, content="Contenido tercero", filename="Tres.pdf", page=9),
    )
    llm_fake.respuesta = (
        "Revise primero la guía [2], confirme el anexo [1], repita [2] y consulte [7]."
    )

    # Pedimos en orden [ID_3, ID_2, ID_1]:
    # [1] -> ID_3, [2] -> ID_2, [3] -> ID_1
    resp = client.post(
        "/responder",
        json={
            "question": "¿Cuál es el orden?",
            "evidenceIds": [str(ID_3), str(ID_2), str(ID_1)],
        },
        headers=_headers("cliente-a"),
    )
    assert resp.status_code == 200
    cuerpo = resp.json()
    assert cuerpo["sufficientEvidence"] is True
    assert cuerpo["fragmentsRequested"] == 3
    assert cuerpo["fragmentsRead"] == 3
    assert cuerpo["model"] == "fake-test"
    assert isinstance(cuerpo["durationMs"], int)

    user_msg = llm_fake.llamadas[0]["user_message"]
    pos_3 = user_msg.index("[1] Tres.pdf, página 9\nContenido tercero")
    pos_2 = user_msg.index("[2] owner/nombre · docs/faq.md, sección 4\nContenido segundo")
    pos_1 = user_msg.index("[3] Uno.pdf, página 1\nContenido primero")
    assert pos_3 < pos_2 < pos_1

    assert cuerpo["citations"] == [
        {
            "n": 2,
            "chunkId": str(ID_2),
            "filename": "faq.md",
            "source": "github",
            "repo": "owner/nombre",
            "path": "docs/faq.md",
            "page": 4,
        },
        {
            "n": 1,
            "chunkId": str(ID_3),
            "filename": "Tres.pdf",
            "source": "upload",
            "repo": None,
            "path": None,
            "page": 9,
        },
    ]
    assert cuerpo["inventedCitations"] == [7]


def test_errores_de_mcp_y_llm_devuelven_502_o_503_sin_filtrar_detalles(
    lector_fake: LectorFragmentosFake,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lector_fake.agregar("cliente-a", _frag(ID_1, content="Texto base"))

    class LectorCaido:
        async def leer(self, ids: list[UUID], cliente_id: str) -> list[Fragmento]:
            raise FragmentosNoDisponiblesError(tipo_causa="ConnectError")

    app.dependency_overrides[obtener_lector_fragmentos] = lambda: LectorCaido()
    app.dependency_overrides[obtener_cliente_llm] = lambda: ClienteLLMFake()
    try:
        with TestClient(app) as c:
            resp_mcp = c.post(
                "/responder",
                json={"question": "¿Hola?", "evidenceIds": [str(ID_1)]},
                headers=_headers("cliente-a"),
            )
        assert resp_mcp.status_code == 502
        assert resp_mcp.json()["error"] == "FRAGMENTS_UNAVAILABLE"
    finally:
        app.dependency_overrides.clear()

    class LLMCuota:
        async def generar(self, system_prompt: str, user_message: str) -> object:
            raise LLMRateLimitedError()

    app.dependency_overrides[obtener_lector_fragmentos] = lambda: lector_fake
    app.dependency_overrides[obtener_cliente_llm] = lambda: LLMCuota()
    try:
        with TestClient(app) as c:
            resp_429 = c.post(
                "/responder",
                json={"question": "¿Hola?", "evidenceIds": [str(ID_1)]},
                headers=_headers("cliente-a"),
            )
        assert resp_429.status_code == 503
        assert resp_429.json()["error"] == "LLM_RATE_LIMITED"
    finally:
        app.dependency_overrides.clear()

    class LLMCaido:
        async def generar(self, system_prompt: str, user_message: str) -> object:
            raise LLMNoDisponibleError(tipo_causa="ReadTimeout")

    app.dependency_overrides[obtener_lector_fragmentos] = lambda: lector_fake
    app.dependency_overrides[obtener_cliente_llm] = lambda: LLMCaido()
    try:
        with caplog.at_level(logging.INFO, logger="agente"):
            with TestClient(app) as c:
                resp_502 = c.post(
                    "/responder",
                    json={"question": "¿Pregunta reservada?", "evidenceIds": [str(ID_1)]},
                    headers=_headers("cliente-a"),
                )
        assert resp_502.status_code == 502
        assert resp_502.json()["error"] == "LLM_UNAVAILABLE"
        assert "Pregunta reservada" not in caplog.text
    finally:
        app.dependency_overrides.clear()


def test_log_por_pedido_no_incluye_pregunta_respuesta_ni_contenido(
    client: TestClient,
    lector_fake: LectorFragmentosFake,
    llm_fake: ClienteLLMFake,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pregunta_sensible = "PREGUNTA_CONFIDENCIAL_DEL_USUARIO_987"
    contenido_sensible = "CONTENIDO_INTERNO_DEL_MANUAL_654"
    respuesta_sensible = "RESPUESTA_REDACTADA_SENSIBLE_321 [1]"

    lector_fake.agregar("cliente-a", _frag(ID_1, content=contenido_sensible))
    llm_fake.respuesta = respuesta_sensible

    with caplog.at_level(logging.INFO, logger="agente"):
        resp = client.post(
            "/responder",
            json={"question": pregunta_sensible, "evidenceIds": [str(ID_1)]},
            headers=_headers("cliente-a"),
        )

    assert resp.status_code == 200
    texto_logs = caplog.text
    assert (
        "Agente responder cliente=cliente-a ids_pedidos=1 fragmentos_leidos=1 "
        "citas=1 citas_inventadas=0 modelo=fake-test llamo_llm=true duracion_ms="
    ) in texto_logs
    assert pregunta_sensible not in texto_logs
    assert contenido_sensible not in texto_logs
    assert respuesta_sensible not in texto_logs


def test_prompt_soporte_exige_no_citar_cuando_falta_informacion(
    client: TestClient,
    lector_fake: LectorFragmentosFake,
    llm_fake: ClienteLLMFake,
) -> None:
    regla_sin_citas = (
        "En ese caso respondé solo eso, en una o dos oraciones, sin citas."
    )
    prompt = cargar_prompt_soporte()
    assert regla_sin_citas in prompt

    lector_fake.agregar("cliente-a", _frag(ID_1, content="Fragmento parcial."))
    llm_fake.respuesta = (
        "No cuento con información suficiente en la documentación disponible "
        "para responder esta consulta."
    )

    resp = client.post(
        "/responder",
        json={"question": "¿Cuál es el código interno?", "evidenceIds": [str(ID_1)]},
        headers=_headers("cliente-a"),
    )
    assert resp.status_code == 200
    cuerpo = resp.json()
    assert regla_sin_citas in llm_fake.llamadas[0]["system_prompt"]
    assert cuerpo["citations"] == []
    assert cuerpo["inventedCitations"] == []
