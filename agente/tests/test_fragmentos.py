"""Pruebas del armado de SQL, parser de `execute_sql` y cliente `LectorFragmentosMCP`."""

from types import SimpleNamespace
from uuid import UUID

import pytest

from auth import TokenInvalidoError
from fragmentos import (
    Fragmento,
    FragmentosNoDisponiblesError,
    LectorFragmentosMCP,
    armar_consulta_fragmentos,
    parsear_respuesta_execute_sql,
    parsear_texto_execute_sql,
)

UUID_1 = UUID("550e8400-e29b-41d4-a716-446655440001")
UUID_2 = UUID("550e8400-e29b-41d4-a716-446655440002")
UUID_3 = UUID("550e8400-e29b-41d4-a716-446655440003")


def test_armar_consulta_fragmentos_filtra_por_cliente_y_escapa_comillas() -> None:
    sql = armar_consulta_fragmentos([UUID_1, UUID_2], "cliente'o'connor")

    assert "SELECT COALESCE(json_agg(t), '[]'::json) AS fragmentos FROM (" in sql
    assert "c.id::text AS chunk_id" in sql
    assert "WHERE d.client_id = 'cliente''o''connor'" in sql
    assert f"AND c.id IN ('{UUID_1}', '{UUID_2}')" in sql
    assert "created_at" not in sql


@pytest.mark.parametrize("cliente_invalido", ["", "   ", "cli\nente", "a" * 101])
def test_armar_consulta_rechaza_cliente_id_invalido(cliente_invalido: str) -> None:
    with pytest.raises(TokenInvalidoError):
        armar_consulta_fragmentos([UUID_1], cliente_invalido)


def test_parser_con_salida_real_de_execute_sql() -> None:
    # Formato real devuelto por `format_text_response(list([r.cells for r in rows]))`
    # en crystaldba/postgres-mcp:0.3.0 (`str(...)` de Python con comillas simples y None).
    salida_real = (
        "[{'fragmentos': ["
        "{'chunk_id': '550e8400-e29b-41d4-a716-446655440001', "
        "'content': 'Para reiniciar el servicio presione Iniciar.', "
        "'page_number': 2, 'chunk_index': 0, "
        "'filename': 'Manual.pdf', 'source': 'upload', 'repo': None, 'path': None}, "
        "{'chunk_id': '550e8400-e29b-41d4-a716-446655440002', "
        "'content': 'Preguntas frecuentes del portal.', "
        "'page_number': 3, 'chunk_index': 1, "
        "'filename': 'faq.md', 'source': 'github', 'repo': 'owner/nombre', 'path': 'docs/faq.md'}"
        "]}]"
    )
    resultado_mcp = SimpleNamespace(
        isError=False,
        content=[SimpleNamespace(type="text", text=salida_real)],
    )

    fragmentos = parsear_respuesta_execute_sql(resultado_mcp)

    assert len(fragmentos) == 2
    assert fragmentos[0] == Fragmento(
        chunk_id=UUID_1,
        content="Para reiniciar el servicio presione Iniciar.",
        page_number=2,
        chunk_index=0,
        filename="Manual.pdf",
        source="upload",
        repo=None,
        path=None,
    )
    assert fragmentos[1].repo == "owner/nombre"
    assert fragmentos[1].path == "docs/faq.md"


def test_parser_con_lista_vacia_de_coalesce() -> None:
    assert parsear_texto_execute_sql("[{'fragmentos': []}]") == []


def test_parser_soporta_comillas_saltos_corchetes_y_palabra_error_en_contenido() -> None:
    contenido_complejo = (
        "Si aparece \"Error: tiempo agotado\" o 'fallo de red' en el paso [1],\n"
        "verifique la conexión y reintente."
    )
    filas_python = [
        {
            "fragmentos": [
                {
                    "chunk_id": str(UUID_1),
                    "content": contenido_complejo,
                    "page_number": 5,
                    "chunk_index": 2,
                    "filename": "Guia.pdf",
                    "source": "upload",
                    "repo": None,
                    "path": None,
                }
            ]
        }
    ]
    # Exactamente lo que hace `format_text_response`: `str(filas_python)`.
    salida_mcp = str(filas_python)

    fragmentos = parsear_texto_execute_sql(salida_mcp)

    assert len(fragmentos) == 1
    assert fragmentos[0].content == contenido_complejo


@pytest.mark.parametrize(
    "texto_invalido",
    [
        "",
        "No results",
        "Error: permission denied for table clientes",
        "[{'otra_clave': []}]",
        "{'fragmentos': []}",
        "[{'fragmentos': 'no-es-lista'}]",
        "[{'fragmentos': [",
        "[{'fragmentos': [{'chunk_id': 'no-uuid', 'content': 'x', 'page_number': 1, 'chunk_index': 0, 'filename': 'a.pdf', 'source': 'upload', 'repo': None, 'path': None}]}]",
        "[{'fecha': datetime.datetime(2026, 1, 1)}]",
    ],
)
def test_parser_rechaza_errores_y_formatos_inesperados(texto_invalido: str) -> None:
    with pytest.raises(FragmentosNoDisponiblesError) as exc_info:
        parsear_texto_execute_sql(texto_invalido)

    # El mensaje de la excepción nunca debe filtrar el texto crudo del proveedor.
    assert "permission denied" not in str(exc_info.value)


def test_parser_rechaza_is_error_true() -> None:
    resultado_mcp = SimpleNamespace(
        isError=True,
        content=[SimpleNamespace(type="text", text="detalle interno")],
    )
    with pytest.raises(FragmentosNoDisponiblesError) as exc_info:
        parsear_respuesta_execute_sql(resultado_mcp)

    assert "detalle interno" not in str(exc_info.value)


def test_lector_mcp_preserva_orden_de_evidence_ids_e_ignora_faltantes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    lector = LectorFragmentosMCP(
        mcp_url="http://mcp-postgres:8000/sse", timeout_segundos=5
    )

    # Simula que PostgreSQL devolvió los fragmentos desordenados (UUID_3 antes que UUID_1)
    # y que UUID_2 no pertenece al cliente o no existe.
    filas_db = [
        {
            "fragmentos": [
                {
                    "chunk_id": str(UUID_3),
                    "content": "Tercero",
                    "page_number": 3,
                    "chunk_index": 0,
                    "filename": "Tres.pdf",
                    "source": "upload",
                    "repo": None,
                    "path": None,
                },
                {
                    "chunk_id": str(UUID_1),
                    "content": "Primero",
                    "page_number": 1,
                    "chunk_index": 0,
                    "filename": "Uno.pdf",
                    "source": "upload",
                    "repo": None,
                    "path": None,
                },
            ]
        }
    ]
    capturado: dict[str, str] = {}

    async def fake_execute_sql(sql: str) -> object:
        capturado["sql"] = sql
        return SimpleNamespace(
            isError=False,
            content=[SimpleNamespace(type="text", text=str(filas_db))],
        )

    monkeypatch.setattr(lector, "_llamar_execute_sql", fake_execute_sql)

    resultado = asyncio.run(lector.leer([UUID_1, UUID_2, UUID_3], "cliente-a"))

    assert [f.chunk_id for f in resultado] == [UUID_1, UUID_3]
    assert "WHERE d.client_id = 'cliente-a'" in capturado["sql"]
