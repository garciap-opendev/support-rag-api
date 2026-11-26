from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    embedding_provider: str = "fake"
    embedding_dimension: int = 1536
    chunk_size: int = 500
    chunk_overlap: int = 100


settings = Settings()
