"""Prueba opcional de integración de `LectorFragmentosMCP` contra un MCP sobre `rag_test`."""

import asyncio
import os
from uuid import UUID

import pytest

from fragmentos import LectorFragmentosMCP


@pytest.mark.integracion
def test_integracion_mcp_aislamiento_entre_clientes_en_rag_test() -> None:
    """Verifica lectura y aislamiento real vía MCP solo cuando se configura `TEST_MCP_URL`."""
    test_mcp_url = os.environ.get("TEST_MCP_URL", "").strip()
    chunk_cliente_a = os.environ.get("TEST_MCP_CHUNK_A", "").strip()
    chunk_cliente_b = os.environ.get("TEST_MCP_CHUNK_B", "").strip()
    if not (test_mcp_url and chunk_cliente_a and chunk_cliente_b):
        pytest.skip(
            "Definí TEST_MCP_URL (conectado a rag_test), TEST_MCP_CHUNK_A y TEST_MCP_CHUNK_B."
        )

    uid_a = UUID(chunk_cliente_a)
    uid_b = UUID(chunk_cliente_b)
    lector = LectorFragmentosMCP(mcp_url=test_mcp_url, timeout_segundos=10)

    leidos_a = asyncio.run(lector.leer([uid_a, uid_b], "cliente-test-a"))
    assert [f.chunk_id for f in leidos_a] == [uid_a]

    leidos_b = asyncio.run(lector.leer([uid_a, uid_b], "cliente-test-b"))
    assert [f.chunk_id for f in leidos_b] == [uid_b]
