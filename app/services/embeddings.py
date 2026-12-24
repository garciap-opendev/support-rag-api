from abc import ABC, abstractmethod
from functools import lru_cache
import hashlib
import math
import random
import time
from typing import Any

from app.config import settings

E5_PASSAGE_PREFIX = "passage: "
E5_QUERY_PREFIX = "query: "


class EmbeddingError(Exception):
    """Raised when embedding generation or provider configuration fails."""


class EmbeddingProvider(ABC):
    """Abstract interface for text embedding providers."""

    @abstractmethod
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Generate embedding vectors for a list of texts."""

    @abstractmethod
    def embed_query(self, text: str) -> list[float]:
        """Generate an embedding vector for a query text."""


class FakeEmbeddingProvider(EmbeddingProvider):
    """Deterministic L2-normalized embedding provider for local/testing use."""

    def __init__(self, dimension: int) -> None:
        if dimension <= 0:
            raise EmbeddingError("La dimensión del embedding debe ser mayor que 0.")
        self.dimension = dimension

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Generate deterministic unit-norm vectors for each input text."""
        embeddings: list[list[float]] = []
        for text in texts:
            seed = hashlib.sha256(text.encode("utf-8")).digest()
            rng = random.Random(seed)
            vector = [rng.uniform(-1.0, 1.0) for _ in range(self.dimension)]
            norm = math.sqrt(sum(value * value for value in vector))
            if norm == 0.0:
                vector[0] = 1.0
                norm = 1.0
            embeddings.append([value / norm for value in vector])
        return embeddings

    def embed_query(self, text: str) -> list[float]:
        """Generate a deterministic unit-norm vector for a query text."""
        if not isinstance(text, str):
            raise EmbeddingError("El texto de consulta debe ser una cadena de texto.")
        return self.embed_texts([text])[0]


def format_passage_text(text: str, prefix: str = E5_PASSAGE_PREFIX) -> str:
    """Prepend the E5 passage prefix unless already present."""
    if not prefix or text.startswith(prefix):
        return text
    return f"{prefix}{text}"


def format_query_text(text: str, prefix: str = E5_QUERY_PREFIX) -> str:
    """Prepend the E5 query prefix unless already present."""
    if not prefix or text.startswith(prefix):
        return text
    return f"{prefix}{text}"


@lru_cache(maxsize=4)
def _load_sentence_transformer(model_name: str) -> Any:
    """Load and cache a SentenceTransformer model by name."""
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:
        raise EmbeddingError(
            "La librería 'sentence-transformers' no está instalada."
        ) from exc

    try:
        return SentenceTransformer(model_name)
    except Exception as exc:
        raise EmbeddingError(
            f"No se pudo cargar el modelo de embeddings '{model_name}': {exc}"
        ) from exc


class SentenceTransformerEmbeddingProvider(EmbeddingProvider):
    """Real embedding provider backed by sentence-transformers (E5-compatible)."""

    def __init__(
        self,
        model_name: str,
        expected_dimension: int | None = None,
        passage_prefix: str = E5_PASSAGE_PREFIX,
        model: Any | None = None,
        query_prefix: str = E5_QUERY_PREFIX,
    ) -> None:
        cleaned_model_name = model_name.strip()
        if not cleaned_model_name:
            raise EmbeddingError(
                "El nombre del modelo de embeddings (EMBEDDING_MODEL) no puede estar vacío."
            )
        if expected_dimension is not None and expected_dimension <= 0:
            raise EmbeddingError("La dimensión del embedding debe ser mayor que 0.")

        self.model_name = cleaned_model_name
        self.expected_dimension = expected_dimension
        self.passage_prefix = passage_prefix
        self.query_prefix = query_prefix
        self._model = model

    def _get_model(self) -> Any:
        """Return the loaded SentenceTransformer instance, loading it lazily if needed."""
        if self._model is None:
            self._model = _load_sentence_transformer(self.model_name)
        return self._model

    def _encode_prepared_texts(self, prepared_texts: list[str]) -> list[list[float]]:
        """Encode already-formatted texts and validate output dimensions and values."""
        model = self._get_model()

        try:
            raw_embeddings = model.encode(
                prepared_texts,
                normalize_embeddings=True,
            )
        except Exception as exc:
            raise EmbeddingError(
                f"Error al generar embeddings con el modelo '{self.model_name}': {exc}"
            ) from exc

        if hasattr(raw_embeddings, "tolist"):
            raw_embeddings = raw_embeddings.tolist()

        if isinstance(raw_embeddings, (str, bytes)):
            raise EmbeddingError(
                f"Formato de embeddings inválido devuelto por el modelo '{self.model_name}'."
            )

        try:
            vectors = [[float(value) for value in vector] for vector in raw_embeddings]
        except Exception as exc:
            raise EmbeddingError(
                f"Formato de embeddings inválido devuelto por el modelo '{self.model_name}': {exc}"
            ) from exc

        if len(vectors) != len(prepared_texts):
            raise EmbeddingError(
                f"Cantidad de embeddings inesperada para el modelo '{self.model_name}': "
                f"se esperaban {len(prepared_texts)}, pero se obtuvieron {len(vectors)}."
            )

        for vector in vectors:
            if not vector:
                raise EmbeddingError(
                    f"El modelo '{self.model_name}' devolvió un embedding vacío."
                )
            if (
                self.expected_dimension is not None
                and len(vector) != self.expected_dimension
            ):
                raise EmbeddingError(
                    f"Dimensión de embedding inesperada para el modelo '{self.model_name}': "
                    f"se esperaba {self.expected_dimension}, pero se obtuvo {len(vector)}."
                )
            if not all(math.isfinite(value) for value in vector):
                raise EmbeddingError(
                    f"El modelo '{self.model_name}' devolvió valores no finitos en el embedding."
                )

        return vectors

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Generate L2-normalized embedding vectors for a list of passage texts."""
        if not texts:
            return []

        prepared_texts = [
            format_passage_text(text, prefix=self.passage_prefix) for text in texts
        ]
        return self._encode_prepared_texts(prepared_texts)

    def embed_query(self, text: str) -> list[float]:
        """Generate an L2-normalized embedding vector for a query text."""
        if not isinstance(text, str):
            raise EmbeddingError("El texto de consulta debe ser una cadena de texto.")

        prepared_text = format_query_text(text, prefix=self.query_prefix)
        return self._encode_prepared_texts([prepared_text])[0]


def get_embedding_provider() -> EmbeddingProvider:
    """Return the configured embedding provider instance."""
    provider_name = settings.embedding_provider.strip().lower()
    if provider_name == "fake":
        return FakeEmbeddingProvider(dimension=settings.embedding_dimension)
    if provider_name in {"sentence-transformers", "sentence_transformers"}:
        return SentenceTransformerEmbeddingProvider(
            model_name=settings.embedding_model,
            expected_dimension=settings.embedding_dimension,
        )
    raise EmbeddingError(
        f"Proveedor de embeddings no soportado: {settings.embedding_provider}"
    )


def precargar_modelo() -> float | None:
    """Precarga el modelo de embeddings en caché y ejecuta un encode de prueba.

    Si el proveedor es 'fake', no hace nada y devuelve None.
    En caso contrario, devuelve los segundos que tardó la carga + warmup.
    """
    provider_name = settings.embedding_provider.strip().lower()
    if provider_name == "fake":
        return None

    inicio = time.perf_counter()
    provider = get_embedding_provider()
    provider.embed_query("warmup")
    return time.perf_counter() - inicio
