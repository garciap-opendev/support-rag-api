from abc import ABC, abstractmethod
import hashlib
import math
import random

from app.config import settings


class EmbeddingError(Exception):
    """Raised when embedding generation or provider configuration fails."""


class EmbeddingProvider(ABC):
    """Abstract interface for text embedding providers."""

    @abstractmethod
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Generate embedding vectors for a list of texts."""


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


def get_embedding_provider() -> EmbeddingProvider:
    """Return the configured embedding provider instance."""
    if settings.embedding_provider == "fake":
        return FakeEmbeddingProvider(dimension=settings.embedding_dimension)
    raise EmbeddingError(
        f"Proveedor de embeddings no soportado: {settings.embedding_provider}"
    )
