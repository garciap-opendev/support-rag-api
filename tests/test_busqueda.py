"""Tests unitarios del servicio de búsqueda vectorial (sin base de datos)."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.services.busqueda import ResultadoBusqueda, buscar_fragmentos
from app.services.embeddings import EmbeddingError


@pytest.mark.parametrize("pregunta", ["", "   ", "\n\t "])
def test_pregunta_vacia_o_solo_espacios_lanza_value_error(
    pregunta: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rechaza preguntas vacías o de solo espacios antes de llamar embeddings o DB."""
    db = MagicMock()
    proveedor_mock = MagicMock()
    monkeypatch.setattr(
        "app.services.busqueda.get_embedding_provider",
        lambda: proveedor_mock,
    )

    with pytest.raises(ValueError, match="pregunta"):
        buscar_fragmentos(db, "omint", pregunta)

    proveedor_mock.embed_query.assert_not_called()
    db.execute.assert_not_called()


@pytest.mark.parametrize("k", [0, -1, -10])
def test_k_menor_a_uno_lanza_value_error(
    k: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rechaza valores de k menores a 1 antes de llamar embeddings o DB."""
    db = MagicMock()
    proveedor_mock = MagicMock()
    monkeypatch.setattr(
        "app.services.busqueda.get_embedding_provider",
        lambda: proveedor_mock,
    )

    with pytest.raises(ValueError, match="k"):
        buscar_fragmentos(db, "omint", "¿Cómo registro un débito?", k=k)

    proveedor_mock.embed_query.assert_not_called()
    db.execute.assert_not_called()


def test_usa_embed_query_con_la_pregunta_y_no_embed_texts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Genera el vector con embed_query (no embed_texts) y mapea ResultadoBusqueda."""
    db = MagicMock()
    doc_id = uuid4()
    chunk_id = uuid4()
    db.execute.return_value.all.return_value = [
        (
            "Para registrar un débito ingrese a la pestaña Débitos.",
            0.15,
            doc_id,
            "Manual_OMINT_Auditor.pdf",
            "upload",
            None,
            None,
            7,
            2,
            chunk_id,
        ),
    ]

    proveedor = MagicMock()
    proveedor.embed_query.return_value = [0.1] * 384
    monkeypatch.setattr("app.services.busqueda.get_embedding_provider", lambda: proveedor)

    pregunta = "¿Cómo registro un débito?"
    resultados = buscar_fragmentos(db, "omint", pregunta, k=3)

    proveedor.embed_query.assert_called_once_with(pregunta)
    proveedor.embed_texts.assert_not_called()
    assert len(resultados) == 1
    assert resultados[0] == ResultadoBusqueda(
        fragmento="Para registrar un débito ingrese a la pestaña Débitos.",
        score=pytest.approx(0.85),
        document_id=doc_id,
        filename="Manual_OMINT_Auditor.pdf",
        source="upload",
        repo=None,
        path=None,
        pagina=7,
        chunk_index=2,
        chunk_id=chunk_id,
    )


def test_propaga_embedding_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Si embed_query lanza EmbeddingError, el servicio la propaga sin consultar la DB."""
    db = MagicMock()
    proveedor = MagicMock()
    proveedor.embed_query.side_effect = EmbeddingError("fallo al codificar la pregunta")
    monkeypatch.setattr("app.services.busqueda.get_embedding_provider", lambda: proveedor)

    with pytest.raises(EmbeddingError, match="fallo al codificar la pregunta"):
        buscar_fragmentos(db, "omint", "¿Cómo cierro una auditoría?")

    db.execute.assert_not_called()


def test_devuelve_lista_vacia_si_no_hay_resultados(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Devuelve lista vacía cuando la consulta no encuentra fragmentos."""
    db = MagicMock()
    db.execute.return_value.all.return_value = []
    proveedor = MagicMock()
    proveedor.embed_query.return_value = [0.0] * 384
    monkeypatch.setattr("app.services.busqueda.get_embedding_provider", lambda: proveedor)

    resultados = buscar_fragmentos(db, "omint", "¿Existe algún documento?")

    assert resultados == []
