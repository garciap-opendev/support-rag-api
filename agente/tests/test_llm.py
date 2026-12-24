"""Pruebas del formato de mensaje `user` y del cliente HTTP `ClienteLLMOpenAI`."""

import asyncio
import json
import logging
from uuid import UUID

import httpx
import pytest

from fragmentos import Fragmento
from llm import (
    ClienteLLMOpenAI,
    LLMNoDisponibleError,
    LLMRateLimitedError,
    armar_mensaje_usuario,
)


def test_armar_mensaje_usuario_formatea_uploads_y_repos_igual_que_la_ui() -> None:
    fragmentos = [
        Fragmento(
            chunk_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
            content="Contenido del PDF subido.",
            page_number=2,
            chunk_index=0,
            filename="Manual_X.pdf",
            source="upload",
            repo=None,
            path=None,
        ),
        Fragmento(
            chunk_id=UUID("550e8400-e29b-41d4-a716-446655440002"),
            content="Contenido del Markdown de repositorio.",
            page_number=3,
            chunk_index=1,
            filename="faq.md",
            source="github",
            repo="owner/nombre",
            path="docs/faq.md",
        ),
    ]

    mensaje = armar_mensaje_usuario("¿Cómo ingreso al portal?", fragmentos)

    esperado = (
        "Pregunta del cliente:\n"
        "¿Cómo ingreso al portal?\n\n"
        "Fragmentos de la documentación:\n"
        "[1] Manual_X.pdf, página 2\n"
        "Contenido del PDF subido.\n\n"
        "[2] owner/nombre · docs/faq.md, sección 3\n"
        "Contenido del Markdown de repositorio."
    )
    assert mensaje == esperado


def test_cliente_openai_envia_request_correcto_y_no_loguea_api_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    capturado: dict[str, object] = {}
    clave_secreta = "sk-clave-secreta-prueba-no-loguear"

    def handler(request: httpx.Request) -> httpx.Response:
        capturado["method"] = request.method
        capturado["url"] = str(request.url)
        capturado["auth"] = request.headers.get("Authorization")
        capturado["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "Para ingresar utilice su usuario [1].",
                        },
                    }
                ]
            },
        )

    cliente = ClienteLLMOpenAI(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        api_key=clave_secreta,
        modelo="gemini-flash-lite-latest",
        temperatura=0.2,
        timeout_segundos=30,
        transport=httpx.MockTransport(handler),
    )

    with caplog.at_level(logging.DEBUG):
        respuesta = asyncio.run(
            cliente.generar("Prompt sistema", "Mensaje usuario")
        )

    assert respuesta.texto == "Para ingresar utilice su usuario [1]."
    assert respuesta.modelo == "gemini-flash-lite-latest"
    assert capturado["method"] == "POST"
    assert (
        capturado["url"]
        == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert capturado["auth"] == f"Bearer {clave_secreta}"
    body = capturado["body"]
    assert isinstance(body, dict)
    assert body["model"] == "gemini-flash-lite-latest"
    assert body["temperature"] == 0.2
    assert "tools" not in body
    assert body["messages"] == [
        {"role": "system", "content": "Prompt sistema"},
        {"role": "user", "content": "Mensaje usuario"},
    ]
    assert clave_secreta not in caplog.text


def test_cliente_openai_429_lanza_rate_limited_sin_reintentar() -> None:
    intentos = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal intentos
        intentos += 1
        return httpx.Response(
            429,
            json={"error": {"message": "Quota exceeded for api key sk-secreto"}},
        )

    cliente = ClienteLLMOpenAI(
        base_url="https://api.proveedor.test/v1",
        api_key="sk-secreto",
        modelo="modelo-prueba",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(LLMRateLimitedError) as exc_info:
        asyncio.run(cliente.generar("Sistema", "Usuario"))

    assert intentos == 1
    assert "sk-secreto" not in str(exc_info.value)
    assert "Quota exceeded" not in str(exc_info.value)


@pytest.mark.parametrize("modo", ["http_500", "timeout", "json_invalido"])
def test_cliente_openai_errores_y_timeout_no_filtran_detalle(modo: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if modo == "timeout":
            raise httpx.ReadTimeout("timeout hacia https://api.proveedor.test?key=secreto", request=request)
        if modo == "json_invalido":
            return httpx.Response(200, json={"sin_choices": []})
        return httpx.Response(500, text="Internal error con sk-secreto-interno")

    cliente = ClienteLLMOpenAI(
        base_url="https://api.proveedor.test/v1",
        api_key="sk-secreto-interno",
        modelo="modelo-prueba",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(LLMNoDisponibleError) as exc_info:
        asyncio.run(cliente.generar("Sistema", "Usuario"))

    assert "sk-secreto-interno" not in str(exc_info.value)
    assert "api.proveedor.test" not in str(exc_info.value)


def test_cliente_openai_sin_historial_mantiene_payload_identico() -> None:
    capturados: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        capturados.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Respuesta [1]."}}]},
        )

    cliente = ClienteLLMOpenAI(
        base_url="https://api.proveedor.test/v1",
        api_key="sk-prueba",
        modelo="modelo-prueba",
        temperatura=0.2,
        transport=httpx.MockTransport(handler),
    )

    asyncio.run(cliente.generar("Sistema", "Usuario"))
    asyncio.run(cliente.generar("Sistema", "Usuario", historial=[]))

    esperado = {
        "model": "modelo-prueba",
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": "Sistema"},
            {"role": "user", "content": "Usuario"},
        ],
    }
    assert capturados == [esperado, esperado]


def test_cliente_openai_con_historial_respeta_orden_system_historial_user() -> None:
    capturado: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        capturado["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Respuesta [1]."}}]},
        )

    cliente = ClienteLLMOpenAI(
        base_url="https://api.proveedor.test/v1",
        api_key="sk-prueba",
        modelo="modelo-prueba",
        temperatura=0.2,
        transport=httpx.MockTransport(handler),
    )
    historial = [
        {"role": "user", "content": "¿Cómo registro un débito?"},
        {"role": "assistant", "content": "Ingrese a la pestaña Débitos."},
    ]

    asyncio.run(cliente.generar("Sistema", "Consulta actual", historial=historial))

    body = capturado["body"]
    assert isinstance(body, dict)
    assert body["messages"] == [
        {"role": "system", "content": "Sistema"},
        {"role": "user", "content": "¿Cómo registro un débito?"},
        {"role": "assistant", "content": "Ingrese a la pestaña Débitos."},
        {"role": "user", "content": "Consulta actual"},
    ]
