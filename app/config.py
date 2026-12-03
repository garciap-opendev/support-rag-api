from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    embedding_provider: str = "sentence-transformers"
    embedding_model: str = "intfloat/multilingual-e5-small"
    embedding_dimension: int = 384
    chunk_size: int = 500
    chunk_overlap: int = 100
    max_upload_mb: int = Field(12, gt=0)
    # Una línea de log por request con consultas y bytes a la base (app/metricas_db.py).
    metricas_db: bool = True


settings = Settings()
