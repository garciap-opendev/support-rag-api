import math
import sys
import types
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from app.config import Settings, settings
from app.services.embeddings import (
    E5_PASSAGE_PREFIX,
    E5_QUERY_PREFIX,
    EmbeddingError,
    FakeEmbeddingProvider,
    SentenceTransformerEmbeddingProvider,
    _load_sentence_transformer,
    format_passage_text,
    format_query_text,
    get_embedding_provider,
    precargar_modelo,
)
from app.services.ingestion import IngestionError, ingest_pdf_document
from app.services.pdf_extractor import PageText


class _StubSentenceTransformerModel:
    """Modelo simulado con interfaz compatible con SentenceTransformer."""

    def __init__(self, dimension: int = 384) -> None:
        self.dimension = dimension
        self.calls: list[tuple[list[str], bool]] = []

    def encode(
        self,
        texts: list[str],
        normalize_embeddings: bool = False,
    ) -> list[list[float]]:
        self.calls.append((list(texts), normalize_embeddings))
        raw_vectors = [
            [float((index + 1) + (pos % 7)) for pos in range(self.dimension)]
            for index in range(len(texts))
        ]
        if not normalize_embeddings:
            return raw_vectors

        normalized: list[list[float]] = []
        for vector in raw_vectors:
            norm = math.sqrt(sum(value * value for value in vector))
            normalized.append([value / norm for value in vector])
        return normalized


def _l2_norm(vector: list[float]) -> float:
    return math.sqrt(sum(value * value for value in vector))


def test_config_defaults_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Los valores por defecto coinciden con intfloat/multilingual-e5-small (384 dims)."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://test:test@localhost:5432/test")
    monkeypatch.delenv("EMBEDDING_PROVIDER", raising=False)
    monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("EMBEDDING_DIMENSION", raising=False)
    monkeypatch.delenv("PRECARGAR_MODELO", raising=False)

    cfg = Settings(_env_file=None)

    assert cfg.embedding_provider == "sentence-transformers"
    assert cfg.embedding_model == "intfloat/multilingual-e5-small"
    assert cfg.embedding_dimension == 384
    assert cfg.precargar_modelo is True


def test_config_precargar_modelo_false_desde_entorno(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PRECARGAR_MODELO=false desactiva la precarga en Settings."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://test:test@localhost:5432/test")
    monkeypatch.setenv("PRECARGAR_MODELO", "false")

    cfg = Settings(_env_file=None)

    assert cfg.precargar_modelo is False


def test_fake_provider_devuelve_dimension_384_y_vectores_normalizados() -> None:
    """FakeEmbeddingProvider genera vectores deterministas de dimensión 384 con norma L2 = 1."""
    provider = FakeEmbeddingProvider(dimension=384)

    vectors_a = provider.embed_texts(["Documento de soporte técnico"])
    vectors_b = provider.embed_texts(["Documento de soporte técnico"])

    assert len(vectors_a) == 1
    assert len(vectors_a[0]) == 384
    assert math.isclose(_l2_norm(vectors_a[0]), 1.0, rel_tol=1e-6)
    assert vectors_a == vectors_b


def test_format_passage_text_antepone_y_no_duplica_prefijo() -> None:
    """format_passage_text agrega 'passage: ' sin duplicarlo si ya existe."""
    assert format_passage_text("Hola mundo") == f"{E5_PASSAGE_PREFIX}Hola mundo"
    assert (
        format_passage_text(f"{E5_PASSAGE_PREFIX}Hola mundo")
        == f"{E5_PASSAGE_PREFIX}Hola mundo"
    )


def test_sentence_transformer_provider_dimension_normalizacion_y_prefijo() -> None:
    """El proveedor real agrega 'passage: ' sin duplicar, normaliza (L2) y devuelve 384 dims."""
    stub_model = _StubSentenceTransformerModel(dimension=384)
    provider = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
        model=stub_model,
    )

    vectors = provider.embed_texts(
        [
            "Política de devoluciones vigente.",
            "passage: Manual de instalación del equipo.",
        ]
    )

    assert len(stub_model.calls) == 1
    sent_texts, normalize_flag = stub_model.calls[0]
    assert sent_texts == [
        "passage: Política de devoluciones vigente.",
        "passage: Manual de instalación del equipo.",
    ]
    assert normalize_flag is True

    assert len(vectors) == 2
    for vector in vectors:
        assert len(vector) == 384
        assert all(isinstance(value, float) for value in vector)
        assert math.isclose(_l2_norm(vector), 1.0, rel_tol=1e-6)


def test_sentence_transformer_provider_lista_vacia() -> None:
    """Si la lista de textos está vacía devuelve [] sin invocar al modelo."""
    stub_model = _StubSentenceTransformerModel(dimension=384)
    provider = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
        model=stub_model,
    )

    assert provider.embed_texts([]) == []
    assert stub_model.calls == []


def test_sentence_transformer_provider_error_dimension_inesperada() -> None:
    """Lanza EmbeddingError si la dimensión devuelta por el modelo no coincide con la esperada."""
    stub_model = _StubSentenceTransformerModel(dimension=128)
    provider = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
        model=stub_model,
    )

    with pytest.raises(EmbeddingError, match="384"):
        provider.embed_texts(["Texto de prueba"])


def test_sentence_transformer_provider_error_al_cargar_modelo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lanza un EmbeddingError descriptivo si falla la carga del modelo."""
    _load_sentence_transformer.cache_clear()

    def _failing_sentence_transformer(model_name: str) -> None:
        raise RuntimeError(f"No se encontró el repositorio {model_name}")

    fake_module = types.SimpleNamespace(
        SentenceTransformer=_failing_sentence_transformer
    )
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_module)

    provider = SentenceTransformerEmbeddingProvider(
        model_name="modelo/inexistente",
        expected_dimension=384,
    )

    with pytest.raises(
        EmbeddingError,
        match="No se pudo cargar el modelo de embeddings 'modelo/inexistente'",
    ):
        provider.embed_texts(["Texto de prueba"])

    _load_sentence_transformer.cache_clear()


def test_sentence_transformer_provider_error_al_generar_embeddings() -> None:
    """Lanza un EmbeddingError descriptivo si falla la generación de embeddings."""
    broken_model = MagicMock()
    broken_model.encode.side_effect = RuntimeError("Memoria insuficiente")

    provider = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
        model=broken_model,
    )

    with pytest.raises(
        EmbeddingError,
        match="Error al generar embeddings con el modelo 'intfloat/multilingual-e5-small'",
    ):
        provider.embed_texts(["Texto de prueba"])


def test_get_embedding_provider_selecciona_segun_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_embedding_provider selecciona 'fake', 'sentence-transformers' o falla si es inválido."""
    monkeypatch.setattr(settings, "embedding_dimension", 384)
    monkeypatch.setattr(settings, "embedding_model", "intfloat/multilingual-e5-small")

    monkeypatch.setattr(settings, "embedding_provider", "fake")
    fake_provider = get_embedding_provider()
    assert isinstance(fake_provider, FakeEmbeddingProvider)
    assert fake_provider.dimension == 384

    monkeypatch.setattr(settings, "embedding_provider", "sentence-transformers")
    real_provider = get_embedding_provider()
    assert isinstance(real_provider, SentenceTransformerEmbeddingProvider)
    assert real_provider.model_name == "intfloat/multilingual-e5-small"
    assert real_provider.expected_dimension == 384

    monkeypatch.setattr(settings, "embedding_provider", "desconocido")
    with pytest.raises(EmbeddingError, match="Proveedor de embeddings no soportado"):
        get_embedding_provider()


def test_ingesta_convierte_error_de_embeddings_en_ingestion_error(
    monkeypatch: pytest.MonkeyPatch,
    db_falsa: MagicMock,
) -> None:
    """Si falla el proveedor de embeddings durante la ingesta, se lanza IngestionError claro."""
    db_falsa.scalar.return_value = None
    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [PageText(page_number=1, text="Contenido válido para fragmentar.")],
    )

    failing_provider = MagicMock()
    failing_provider.embed_texts.side_effect = EmbeddingError(
        "No se pudo cargar el modelo de embeddings 'intfloat/multilingual-e5-small': fallo simulado"
    )
    monkeypatch.setattr(
        "app.services.ingestion.get_embedding_provider",
        lambda: failing_provider,
    )

    with pytest.raises(
        IngestionError,
        match="No se pudo cargar el modelo de embeddings 'intfloat/multilingual-e5-small'",
    ):
        ingest_pdf_document(
            db=db_falsa,
            client_id="cliente-demo",
            filename="manual.pdf",
            file_bytes=b"%PDF-1.4 contenido",
        )

    db_falsa.commit.assert_not_called()


def test_load_sentence_transformer_cachea_modelo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El modelo de SentenceTransformer se carga una sola vez por nombre y se reutiliza."""
    _load_sentence_transformer.cache_clear()
    load_calls: list[str] = []

    def _fake_sentence_transformer(model_name: str) -> _StubSentenceTransformerModel:
        load_calls.append(model_name)
        return _StubSentenceTransformerModel(dimension=384)

    fake_module = types.SimpleNamespace(SentenceTransformer=_fake_sentence_transformer)
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_module)

    provider_a = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
    )
    provider_b = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
    )

    vectors_a = provider_a.embed_texts(["Primer fragmento"])
    vectors_b = provider_b.embed_texts(["Segundo fragmento"])

    assert load_calls == ["intfloat/multilingual-e5-small"]
    assert len(vectors_a[0]) == 384
    assert len(vectors_b[0]) == 384

    _load_sentence_transformer.cache_clear()


def test_post_documents_devuelve_500_generico_si_fallan_embeddings(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/documents devuelve 500 INTERNAL_ERROR sin exponer el detalle interno."""
    db_falsa.scalar.return_value = None
    monkeypatch.setattr(
        "app.services.ingestion.extract_text_from_pdf",
        lambda _bytes: [PageText(page_number=1, text="Contenido de prueba.")],
    )

    failing_provider = MagicMock()
    failing_provider.embed_texts.side_effect = EmbeddingError(
        "Error al generar embeddings con el modelo 'intfloat/multilingual-e5-small': fallo simulado"
    )
    monkeypatch.setattr(
        "app.services.ingestion.get_embedding_provider",
        lambda: failing_provider,
    )

    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("cliente-demo"),
        files={"file": ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")},
    )

    assert respuesta.status_code == 500
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "INTERNAL_ERROR"
    assert "intfloat/multilingual-e5-small" not in cuerpo["mensaje"]
    assert "fallo simulado" not in cuerpo["mensaje"]


def test_format_query_text_antepone_y_no_duplica_prefijo() -> None:
    """format_query_text agrega 'query: ' sin duplicarlo si ya existe."""
    assert (
        format_query_text("¿Cómo reinicio el equipo?")
        == f"{E5_QUERY_PREFIX}¿Cómo reinicio el equipo?"
    )
    assert (
        format_query_text(f"{E5_QUERY_PREFIX}¿Cómo reinicio el equipo?")
        == f"{E5_QUERY_PREFIX}¿Cómo reinicio el equipo?"
    )


def test_fake_provider_embed_query_dimension_384_y_determinismo() -> None:
    """FakeEmbeddingProvider.embed_query genera vectores deterministas de 384 dims con norma L2 = 1."""
    provider = FakeEmbeddingProvider(dimension=384)

    vector_a = provider.embed_query("¿Cuál es el horario de soporte?")
    vector_b = provider.embed_query("¿Cuál es el horario de soporte?")
    vector_otro = provider.embed_query("¿Cómo solicito una devolución?")

    assert len(vector_a) == 384
    assert all(isinstance(value, float) for value in vector_a)
    assert math.isclose(_l2_norm(vector_a), 1.0, rel_tol=1e-6)
    assert vector_a == vector_b
    assert vector_a != vector_otro


def test_sentence_transformer_provider_embed_query_prefijo_dimension_y_normalizacion() -> None:
    """embed_query agrega 'query: ' una sola vez, normaliza (L2) y devuelve 384 dims."""
    stub_model = _StubSentenceTransformerModel(dimension=384)
    provider = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
        model=stub_model,
    )

    vector_sin_prefijo = provider.embed_query("¿Cómo configuro la red?")
    vector_con_prefijo = provider.embed_query("query: ¿Cómo configuro la red?")

    assert stub_model.calls == [
        (["query: ¿Cómo configuro la red?"], True),
        (["query: ¿Cómo configuro la red?"], True),
    ]

    for vector in (vector_sin_prefijo, vector_con_prefijo):
        assert len(vector) == 384
        assert all(isinstance(value, float) for value in vector)
        assert math.isclose(_l2_norm(vector), 1.0, rel_tol=1e-6)

    assert vector_sin_prefijo == vector_con_prefijo


def test_sentence_transformer_provider_embed_query_error_dimension_inesperada() -> None:
    """embed_query lanza EmbeddingError si la dimensión devuelta no coincide con la esperada."""
    stub_model = _StubSentenceTransformerModel(dimension=128)
    provider = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
        model=stub_model,
    )

    with pytest.raises(EmbeddingError, match="384"):
        provider.embed_query("Consulta de prueba")


def test_sentence_transformer_provider_embed_query_error_al_cargar_modelo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """embed_query lanza EmbeddingError descriptivo si falla la carga del modelo."""
    _load_sentence_transformer.cache_clear()

    def _failing_sentence_transformer(model_name: str) -> None:
        raise RuntimeError(f"No se encontró el repositorio {model_name}")

    fake_module = types.SimpleNamespace(
        SentenceTransformer=_failing_sentence_transformer
    )
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_module)

    provider = SentenceTransformerEmbeddingProvider(
        model_name="modelo/inexistente",
        expected_dimension=384,
    )

    with pytest.raises(
        EmbeddingError,
        match="No se pudo cargar el modelo de embeddings 'modelo/inexistente'",
    ):
        provider.embed_query("Consulta de prueba")

    _load_sentence_transformer.cache_clear()


def test_sentence_transformer_provider_embed_query_error_al_generar_embedding() -> None:
    """embed_query lanza EmbeddingError descriptivo si falla el modelo al codificar."""
    broken_model = MagicMock()
    broken_model.encode.side_effect = RuntimeError("Memoria insuficiente")

    provider = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
        model=broken_model,
    )

    with pytest.raises(
        EmbeddingError,
        match="Error al generar embeddings con el modelo 'intfloat/multilingual-e5-small'",
    ):
        provider.embed_query("Consulta de prueba")


@pytest.mark.parametrize(
    "raw_output",
    [
        [],
        "salida-invalida",
        [[float("nan")] * 384],
    ],
)
def test_sentence_transformer_provider_embed_query_error_salida_invalida(
    raw_output: object,
) -> None:
    """embed_query lanza EmbeddingError ante salidas vacías, con formato inválido o no finitas."""
    broken_model = MagicMock()
    broken_model.encode.return_value = raw_output

    provider = SentenceTransformerEmbeddingProvider(
        model_name="intfloat/multilingual-e5-small",
        expected_dimension=384,
        model=broken_model,
    )

    with pytest.raises(EmbeddingError):
        provider.embed_query("Consulta de prueba")


def test_precargar_modelo_con_fake_devuelve_none_sin_cargar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con EMBEDDING_PROVIDER=fake, precargar_modelo() devuelve None sin cargar nada."""
    monkeypatch.setattr(settings, "embedding_provider", "fake")
    mock_get_provider = MagicMock()
    mock_load = MagicMock()
    monkeypatch.setattr(
        "app.services.embeddings.get_embedding_provider", mock_get_provider
    )
    monkeypatch.setattr(
        "app.services.embeddings._load_sentence_transformer", mock_load
    )

    resultado = precargar_modelo()

    assert resultado is None
    mock_get_provider.assert_not_called()
    mock_load.assert_not_called()


def test_precargar_modelo_con_sentence_transformers_carga_una_vez_y_calienta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con sentence-transformers, precargar_modelo() carga una sola vez, hace warmup y devuelve tiempo >= 0."""
    _load_sentence_transformer.cache_clear()
    load_calls: list[str] = []
    stub_model = _StubSentenceTransformerModel(dimension=384)

    def _fake_sentence_transformer(model_name: str) -> _StubSentenceTransformerModel:
        load_calls.append(model_name)
        return stub_model

    fake_module = types.SimpleNamespace(SentenceTransformer=_fake_sentence_transformer)
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_module)
    monkeypatch.setattr(settings, "embedding_provider", "sentence-transformers")
    monkeypatch.setattr(settings, "embedding_model", "intfloat/multilingual-e5-small")
    monkeypatch.setattr(settings, "embedding_dimension", 384)

    try:
        duracion = precargar_modelo()

        assert isinstance(duracion, float)
        assert duracion >= 0.0
        assert load_calls == ["intfloat/multilingual-e5-small"]
        assert stub_model.calls == [(["query: warmup"], True)]

        # Una consulta posterior reutiliza el modelo ya cacheado sin recargarlo.
        vector = get_embedding_provider().embed_query("consulta posterior")
        assert len(vector) == 384
        assert load_calls == ["intfloat/multilingual-e5-small"]
    finally:
        _load_sentence_transformer.cache_clear()
