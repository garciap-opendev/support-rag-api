"""Configuración base y fixtures compartidas para los tests unitarios del agente."""

from collections.abc import Generator
import os

from helpers import JWT_SECRET_TEST

# Fija variables seguras antes de importar `config` o `main`, garantizando que las
# pruebas automáticas corran siempre en memoria (`fake`) sin red ni base de datos.
os.environ["JWT_SECRET"] = JWT_SECRET_TEST
os.environ["JWT_ALGORITHM"] = "HS256"
os.environ["FRAGMENTOS_BACKEND"] = "fake"
os.environ["LLM_PROVIDER"] = "fake"
os.environ["LLM_BASE_URL"] = ""
os.environ["LLM_MODEL"] = ""
os.environ["LLM_API_KEY"] = ""
os.environ["AGENTE_MAX_IDS"] = "20"
os.environ["MAX_QUERY_CHARS"] = "1000"

from fastapi.testclient import TestClient  # noqa: E402
import pytest  # noqa: E402

from fragmentos import LectorFragmentosFake  # noqa: E402
from llm import ClienteLLMFake  # noqa: E402
from main import (  # noqa: E402
    app,
    obtener_cliente_llm,
    obtener_lector_fragmentos,
)


@pytest.fixture
def lector_fake() -> LectorFragmentosFake:
    return LectorFragmentosFake()


@pytest.fixture
def llm_fake() -> ClienteLLMFake:
    return ClienteLLMFake(
        respuesta="Según la documentación oficial [1], debe seguir estos pasos.",
        modelo="fake-test",
    )


@pytest.fixture
def client(
    lector_fake: LectorFragmentosFake,
    llm_fake: ClienteLLMFake,
) -> Generator[TestClient, None, None]:
    app.dependency_overrides[obtener_lector_fragmentos] = lambda: lector_fake
    app.dependency_overrides[obtener_cliente_llm] = lambda: llm_fake
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
