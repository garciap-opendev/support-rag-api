import json
import logging
import re
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import InitErrorDetails, PydanticCustomError
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

logger = logging.getLogger(__name__)

JWT_SECRET_MIN_LENGTH = 32
ALLOWED_JWT_ALGORITHMS = frozenset({"HS256"})
ALLOWED_EVIDENCIA_BACKENDS = frozenset({"umbral", "desactivado"})
EVIDENCIA_MAX_CARACTERES_MIN = 500
PROVEEDORES_GIT_SOPORTADOS = frozenset({"github", "gitlab"})
REPO_SLUG_REGEX = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GITLAB_SEGMENTO_REGEX = re.compile(r"^[A-Za-z0-9_.-]+$")
MAX_CLIENTE_ID_LEN = 100
DEFAULT_CLIENTES: tuple[tuple[str, str], ...] = (("omint", "OMINT"),)
# Rango del sync programado (0 = apagado). Sin GITHUB_TOKEN, GitHub permite 60 pedidos por hora.
SYNC_INTERVALO_MIN = 5
SYNC_INTERVALO_MAX = 1440


def _tiene_caracteres_control(texto: str) -> bool:
    """Indica si el texto contiene caracteres de control ASCII o C1."""
    return any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in texto)


def validar_cliente_id_config(valor: str) -> str:
    """Valida un `clienteId` para `CLIENTES` con las mismas reglas que acepta el JWT."""
    if not isinstance(valor, str):
        raise ValueError("CLIENTES: el id de cliente debe ser texto.")
    limpio = valor.strip(" ")
    if _tiene_caracteres_control(limpio):
        raise ValueError("CLIENTES: el id de cliente no puede contener caracteres de control.")
    if not limpio:
        raise ValueError("CLIENTES: el id de cliente no puede estar vacío.")
    if len(limpio) > MAX_CLIENTE_ID_LEN:
        raise ValueError(
            f"CLIENTES: el id de cliente supera el máximo de {MAX_CLIENTE_ID_LEN} caracteres."
        )
    if any(ch.isspace() for ch in limpio):
        raise ValueError(
            f"CLIENTES: el id de cliente '{limpio}' no puede contener espacios."
        )
    return limpio


def es_slug_gitlab_valido(value: str) -> bool:
    """Valida rutas de GitLab de 2 o más segmentos (`grupo/.../proyecto`), sin vacíos, `.` ni `..`."""
    if not value:
        return False
    segmentos = value.split("/")
    if len(segmentos) < 2:
        return False
    for segmento in segmentos:
        if not segmento or segmento in {".", ".."}:
            return False
        if not GITLAB_SEGMENTO_REGEX.fullmatch(segmento):
            return False
    return True


def validar_url_api_git(value: str) -> str:
    """Valida que una URL base de API personalizada comience con `https://` y tenga host."""
    cleaned = value.strip().rstrip("/")
    if (
        not cleaned.startswith("https://")
        or any(ch.isspace() for ch in cleaned)
        or not urlsplit(cleaned).netloc
    ):
        raise ValueError(
            f"URL de API inválida '{value}': debe empezar con 'https://'."
        )
    return cleaned


def validar_url_agente(value: str) -> str:
    """Valida que `AGENTE_URL` comience con `http://` o `https://`, tenga host y quede sin barra final."""
    cleaned = value.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError(
            "AGENTE_URL inválida: debe empezar con 'http://' o 'https://' y tener un host válido."
        ) from None
    if (
        not cleaned.startswith(("http://", "https://"))
        or any(ch.isspace() for ch in cleaned)
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "AGENTE_URL inválida: debe empezar con 'http://' o 'https://' y tener un host válido."
        )
    return cleaned


class RepoConfig(BaseModel):
    """Configuración de un repositorio de GitHub o GitLab asociado a un cliente."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    repo: str
    rama: str = "main"
    carpeta: str | None = None
    activo: bool = True
    proveedor: str = "github"
    url: str | None = None

    @field_validator("proveedor")
    @classmethod
    def validate_proveedor(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned not in PROVEEDORES_GIT_SOPORTADOS:
            soportados = ", ".join(sorted(PROVEEDORES_GIT_SOPORTADOS))
            raise ValueError(
                f"Proveedor '{value}' no soportado: valores permitidos: {soportados}."
            )
        return cleaned

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validar_url_api_git(value)

    @field_validator("rama")
    @classmethod
    def validate_rama(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("La rama no puede estar vacía.")
        return cleaned

    @field_validator("carpeta")
    @classmethod
    def validate_carpeta(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().strip("/").strip()
        return cleaned or None

    @model_validator(mode="after")
    def validate_repo_segun_proveedor(self) -> "RepoConfig":
        raw = self.repo
        cleaned = raw.strip()
        if self.proveedor == "gitlab":
            if not es_slug_gitlab_valido(cleaned):
                raise ValueError(
                    f"Formato de repo inválido '{raw}' para gitlab: debe ser "
                    "'grupo/proyecto' o 'grupo/subgrupo/.../proyecto'."
                )
        else:
            if not REPO_SLUG_REGEX.fullmatch(cleaned):
                raise ValueError(
                    f"Formato de repo inválido '{raw}': debe ser 'owner/nombre'."
                )
        self.repo = cleaned
        return self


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
    # Clientes iniciales cargados al arrancar (formato "id:Nombre" separado por comas).
    clientes: Annotated[tuple[tuple[str, str], ...], NoDecode] = DEFAULT_CLIENTES
    embedding_provider: str = "sentence-transformers"
    embedding_model: str = "intfloat/multilingual-e5-small"
    embedding_dimension: int = 384
    chunk_size: int = 500
    chunk_overlap: int = 100
    # Elimina encabezados, pies y números de página repetidos al ingerir PDFs.
    pdf_limpiar_repetidos: bool = True
    max_upload_mb: int = Field(12, gt=0)
    max_query_chars: int = Field(1000, gt=0)
    evidencia_backend: str = "umbral"
    umbral_evidencia: float = Field(0.865, gt=0, le=1)
    # Filtros deterministas sobre evidencia suficiente (solo aplican con EVIDENCIA_BACKEND=umbral).
    filtro_sin_sentido: bool = True
    filtro_lexico: bool = True
    # Selección de evidencia para el MVP3 (MS1): score mínimo por fragmento y topes opcionales.
    evidencia_score_minimo: float = Field(0.84, ge=0, le=1)
    evidencia_max_fragmentos: int = Field(20, ge=1, le=20)
    evidencia_max_caracteres: int = 0
    jwt_secret: SecretStr
    jwt_algorithm: str = "HS256"
    # Vigencia en horas del token emitido por POST /api/login (entre 1 y 168).
    login_horas: int = Field(8, ge=1, le=168)
    # Una línea de log por request con consultas, tráfico en MB y MB/s a la base (app/metricas_db.py).
    metricas_db: bool = True
    # Mapa clienteId -> lista de repositorios de GitHub o GitLab configurados (JSON en REPOS_POR_CLIENTE).
    repos_por_cliente: Annotated[dict[str, list[RepoConfig]], NoDecode] = Field(
        default_factory=dict
    )

    @field_validator("clientes", mode="before")
    @classmethod
    def parse_clientes(cls, value: object) -> object:
        if isinstance(value, str):
            if not value.strip():
                raise ValueError(
                    "CLIENTES no puede estar vacío. Usá el formato 'id:Nombre' separado por comas."
                )
            pares: list[tuple[str, str]] = []
            for entrada in value.split(","):
                if not entrada.strip():
                    raise ValueError(
                        "CLIENTES contiene una entrada vacía (revisá comas sobrantes)."
                    )
                if ":" not in entrada:
                    raise ValueError(
                        f"CLIENTES: entrada inválida '{entrada.strip()}', debe tener el formato 'id:Nombre'."
                    )
                raw_id, raw_nombre = entrada.split(":", 1)
                pares.append((raw_id, raw_nombre))
            return tuple(pares)
        if isinstance(value, (list, tuple)):
            if not value:
                raise ValueError("CLIENTES no puede estar vacío.")
            pares_seq: list[tuple[str, str]] = []
            for item in value:
                if (
                    not isinstance(item, (list, tuple))
                    or len(item) != 2
                    or not isinstance(item[0], str)
                    or not isinstance(item[1], str)
                ):
                    raise ValueError(
                        "CLIENTES debe ser una lista de pares (id, nombre) o una cadena 'id:Nombre' separada por comas."
                    )
                pares_seq.append((item[0], item[1]))
            return tuple(pares_seq)
        raise ValueError(
            "CLIENTES debe ser una cadena 'id:Nombre' separada por comas."
        )

    @field_validator("clientes")
    @classmethod
    def validate_clientes(
        cls, value: tuple[tuple[str, str], ...]
    ) -> tuple[tuple[str, str], ...]:
        if not value:
            raise ValueError("CLIENTES no puede estar vacío.")
        vistos: dict[str, str] = {}
        limpios: list[tuple[str, str]] = []
        for raw_id, raw_nombre in value:
            cliente_id = validar_cliente_id_config(raw_id)
            nombre = raw_nombre.strip(" ")
            if _tiene_caracteres_control(nombre):
                raise ValueError(
                    f"CLIENTES: el nombre del cliente '{cliente_id}' no puede contener caracteres de control."
                )
            if not nombre:
                raise ValueError(
                    f"CLIENTES: el nombre del cliente '{cliente_id}' no puede estar vacío."
                )
            clave = cliente_id.lower()
            if clave in vistos:
                raise ValueError(f"CLIENTES: cliente duplicado '{cliente_id}'.")
            vistos[clave] = cliente_id
            limpios.append((cliente_id, nombre))
        return tuple(limpios)

    @field_validator("repos_por_cliente", mode="before")
    @classmethod
    def parse_repos_por_cliente(cls, value: object) -> object:
        if value is None:
            return {}
        if isinstance(value, str):
            texto = value.strip()
            if not texto:
                return {}
            try:
                parsed = json.loads(texto)
            except json.JSONDecodeError:
                raise ValueError("REPOS_POR_CLIENTE tiene un JSON inválido.") from None
            if not isinstance(parsed, dict):
                raise ValueError(
                    "REPOS_POR_CLIENTE debe ser un objeto JSON con claves de cliente."
                )
            return parsed
        if not isinstance(value, dict):
            raise ValueError(
                "REPOS_POR_CLIENTE debe ser un objeto JSON con claves de cliente."
            )
        return value

    @field_validator("repos_por_cliente")
    @classmethod
    def validate_repos_por_cliente(
        cls, value: dict[str, list[RepoConfig]]
    ) -> dict[str, list[RepoConfig]]:
        for cliente_id, repos in value.items():
            if not cliente_id.strip():
                raise ValueError(
                    "REPOS_POR_CLIENTE no admite claves de cliente vacías o solo espacios."
                )
            if cliente_id != cliente_id.strip():
                raise ValueError(
                    f"REPOS_POR_CLIENTE: el cliente '{cliente_id}' no puede tener espacios al inicio o al final."
                )
            vistos: dict[str, str] = {}
            for repo_cfg in repos:
                clave = repo_cfg.repo.lower()
                if clave in vistos:
                    if vistos[clave] != repo_cfg.proveedor:
                        raise ValueError(
                            f"REPOS_POR_CLIENTE: el cliente '{cliente_id}' tiene el repo "
                            f"repetido '{repo_cfg.repo}' entre proveedores "
                            f"('{vistos[clave]}' y '{repo_cfg.proveedor}')."
                        )
                    raise ValueError(
                        f"REPOS_POR_CLIENTE: el cliente '{cliente_id}' tiene el repo repetido '{repo_cfg.repo}'."
                    )
                vistos[clave] = repo_cfg.proveedor
        return value
    github_token: SecretStr | None = None
    github_api_url: str = "https://api.github.com"
    github_timeout_segundos: float = 15
    gitlab_token: SecretStr | None = None
    gitlab_api_url: str = "https://gitlab.com/api/v4"
    gitlab_timeout_segundos: float = 15
    # Precarga el modelo de embeddings al arrancar la API (false para arrancar más rápido con --reload).
    precargar_modelo: bool = True
    # Habilita la página HTML de prueba GET /ui (no habilitar en producción).
    ui_habilitada: bool = False
    # Habilita la pantalla HTML de login y chat GET /plataforma (no habilitar en producción).
    plataforma_habilitada: bool = False
    # URL interna del servicio agente en Docker Compose (no usar localhost dentro del contenedor api).
    agente_url: str = "http://agente:8001"
    # Timeout HTTP hacia el agente; debe superar LLM_TIMEOUT_SEGUNDOS (60 s) del agente.
    agente_timeout_segundos: float = Field(90, gt=0)
    # Sync programado de repos de GitHub o GitLab: cada cuántos minutos (0 = apagado; si no, entre 5 y 1440).
    sync_intervalo_minutos: int = 0
    # Corre una ronda apenas arranca la API, en segundo plano (solo si el intervalo es mayor que 0).
    sync_al_arrancar: bool = False

    @field_validator("agente_url")
    @classmethod
    def validate_agente_url(cls, value: str) -> str:
        return validar_url_agente(value)

    @field_validator("sync_intervalo_minutos")
    @classmethod
    def validate_sync_intervalo_minutos(cls, value: int) -> int:
        if value == 0 or SYNC_INTERVALO_MIN <= value <= SYNC_INTERVALO_MAX:
            return value
        raise ValueError(
            f"SYNC_INTERVALO_MINUTOS inválido ({value}): usá 0 para apagarlo o un valor "
            f"entre {SYNC_INTERVALO_MIN} y {SYNC_INTERVALO_MAX}. Menos de {SYNC_INTERVALO_MIN} "
            "puede agotar el límite de GitHub (60 pedidos por hora sin token)."
        )

    @field_validator("evidencia_max_caracteres")
    @classmethod
    def validate_evidencia_max_caracteres(cls, value: int) -> int:
        if value == 0 or value >= EVIDENCIA_MAX_CARACTERES_MIN:
            return value
        raise ValueError(
            f"EVIDENCIA_MAX_CARACTERES inválido ({value}): usá 0 para sin tope o un valor "
            f"mayor o igual a {EVIDENCIA_MAX_CARACTERES_MIN}."
        )

    @field_validator("evidencia_backend")
    @classmethod
    def validate_evidencia_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ALLOWED_EVIDENCIA_BACKENDS:
            allowed = ", ".join(sorted(ALLOWED_EVIDENCIA_BACKENDS))
            raise ValueError(
                f"EVIDENCIA_BACKEND inválido '{value}': valores permitidos: {allowed}."
            )
        return normalized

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
        if self.evidencia_score_minimo > self.umbral_evidencia:
            logger.warning(
                "EVIDENCIA_SCORE_MINIMO (%s) es mayor que UMBRAL_EVIDENCIA (%s): "
                "evidence puede quedar vacía aunque haya evidencia suficiente.",
                self.evidencia_score_minimo,
                self.umbral_evidencia,
            )


settings = Settings()
