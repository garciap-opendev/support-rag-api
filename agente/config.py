"""Configuración del servicio agente cargada desde variables de entorno."""

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_core import InitErrorDetails, PydanticCustomError
from pydantic_settings import BaseSettings, SettingsConfigDict

JWT_SECRET_MIN_LENGTH = 32
ALLOWED_JWT_ALGORITHMS = frozenset({"HS256"})
ALLOWED_FRAGMENTOS_BACKENDS = frozenset({"mcp", "fake"})
ALLOWED_LLM_PROVIDERS = frozenset({"openai", "fake"})


def _safe_validation_error(loc: str, code: str, message: str) -> ValidationError:
    """Construye un ValidationError sin exponer nunca valores sensibles."""
    return ValidationError.from_exception_data(
        title="Settings",
        line_errors=[
            InitErrorDetails(
                type=PydanticCustomError(code, message),
                loc=(loc,),
                input="**********",
            )
        ],
        hide_input=True,
    )


class Settings(BaseSettings):
    """Variables de configuración propias del agente de respuesta."""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
    )

    jwt_secret: SecretStr
    jwt_algorithm: str = "HS256"

    fragmentos_backend: str = "mcp"
    mcp_url: str = "http://mcp-postgres:8000/sse"
    mcp_timeout_segundos: float = Field(15, gt=0)
    agente_max_ids: int = Field(20, ge=1)

    llm_provider: str = "openai"
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_timeout_segundos: float = Field(60, gt=0)
    llm_temperatura: float = Field(0.2, ge=0.0, le=2.0)

    max_query_chars: int = Field(1000, gt=0)

    @field_validator("jwt_algorithm")
    @classmethod
    def validate_jwt_algorithm(cls, value: str) -> str:
        normalized = value.strip()
        if normalized not in ALLOWED_JWT_ALGORITHMS:
            allowed = ", ".join(sorted(ALLOWED_JWT_ALGORITHMS))
            raise ValueError(f"JWT_ALGORITHM inválido: solo se permite {allowed}.")
        return normalized

    @field_validator("fragmentos_backend")
    @classmethod
    def validate_fragmentos_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ALLOWED_FRAGMENTOS_BACKENDS:
            allowed = ", ".join(sorted(ALLOWED_FRAGMENTOS_BACKENDS))
            raise ValueError(
                f"FRAGMENTOS_BACKEND inválido: valores permitidos: {allowed}."
            )
        return normalized

    @field_validator("llm_provider")
    @classmethod
    def validate_llm_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ALLOWED_LLM_PROVIDERS:
            allowed = ", ".join(sorted(ALLOWED_LLM_PROVIDERS))
            raise ValueError(f"LLM_PROVIDER inválido: valores permitidos: {allowed}.")
        return normalized

    def model_post_init(self, __context: object) -> None:
        raw_secret = self.jwt_secret.get_secret_value()
        stripped_secret = raw_secret.strip()
        if not stripped_secret:
            raise _safe_validation_error(
                "jwt_secret", "jwt_secret", "JWT_SECRET no puede estar vacío."
            )
        if (
            len(stripped_secret) < JWT_SECRET_MIN_LENGTH
            or len(raw_secret.encode("utf-8")) < JWT_SECRET_MIN_LENGTH
        ):
            raise _safe_validation_error(
                "jwt_secret",
                "jwt_secret",
                f"JWT_SECRET debe tener al menos {JWT_SECRET_MIN_LENGTH} caracteres/bytes para HS256.",
            )

        self.mcp_url = self.mcp_url.strip()
        if self.fragmentos_backend == "mcp" and not self.mcp_url:
            raise _safe_validation_error(
                "mcp_url",
                "mcp_url",
                "MCP_URL es obligatoria cuando FRAGMENTOS_BACKEND=mcp.",
            )

        self.llm_base_url = self.llm_base_url.strip()
        self.llm_model = self.llm_model.strip()

        if self.llm_provider == "openai":
            faltantes: list[str] = []
            if not self.llm_base_url:
                faltantes.append("LLM_BASE_URL")
            if not self.llm_model:
                faltantes.append("LLM_MODEL")
            if not self.llm_api_key.get_secret_value().strip():
                faltantes.append("LLM_API_KEY")
            if faltantes:
                lista = ", ".join(faltantes)
                raise _safe_validation_error(
                    faltantes[0].lower(),
                    "llm_config_missing",
                    f"Configuración incompleta para LLM_PROVIDER=openai; faltan variables obligatorias: {lista}.",
                )


settings = Settings()
