from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_core import InitErrorDetails, PydanticCustomError
from pydantic_settings import BaseSettings, SettingsConfigDict

JWT_SECRET_MIN_LENGTH = 32
ALLOWED_JWT_ALGORITHMS = frozenset({"HS256"})


def _jwt_secret_validation_error(message: str) -> ValidationError:
    """Construye un ValidationError para JWT_SECRET sin incluir nunca su valor crudo."""
    return ValidationError.from_exception_data(
        title="Settings",
        line_errors=[
            InitErrorDetails(
                type=PydanticCustomError("jwt_secret", message),
                loc=("jwt_secret",),
                input="**********",
            )
        ],
        hide_input=True,
    )


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: str
    embedding_provider: str = "sentence-transformers"
    embedding_model: str = "intfloat/multilingual-e5-small"
    embedding_dimension: int = 384
    chunk_size: int = 500
    chunk_overlap: int = 100
    max_upload_mb: int = Field(12, gt=0)
    max_query_chars: int = Field(1000, gt=0)
    jwt_secret: SecretStr
    jwt_algorithm: str = "HS256"
    # Una línea de log por request con consultas, tráfico en MB y MB/s a la base (app/metricas_db.py).
    metricas_db: bool = True
    github_token: SecretStr | None = None
    github_api_url: str = "https://api.github.com"
    github_timeout_segundos: float = 15

    @field_validator("jwt_algorithm")
    @classmethod
    def validate_jwt_algorithm(cls, value: str) -> str:
        normalized = value.strip()
        if normalized not in ALLOWED_JWT_ALGORITHMS:
            allowed = ", ".join(sorted(ALLOWED_JWT_ALGORITHMS))
            raise ValueError(
                f"JWT_ALGORITHM inválido: solo se permite {allowed}."
            )
        return normalized

    def model_post_init(self, __context: object) -> None:
        raw_secret = self.jwt_secret.get_secret_value()
        stripped = raw_secret.strip()
        if not stripped:
            raise _jwt_secret_validation_error("JWT_SECRET no puede estar vacío.")
        if (
            len(stripped) < JWT_SECRET_MIN_LENGTH
            or len(raw_secret.encode("utf-8")) < JWT_SECRET_MIN_LENGTH
        ):
            raise _jwt_secret_validation_error(
                f"JWT_SECRET debe tener al menos {JWT_SECRET_MIN_LENGTH} caracteres/bytes para HS256."
            )


settings = Settings()
