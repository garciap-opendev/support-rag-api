from pathlib import Path
import re

from app.config import Settings

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE_PATH = REPO_ROOT / "Dockerfile"
DOCKER_COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"


def _extract_dockerfile_env(content: str, var_name: str) -> str:
    match = re.search(rf"\b{re.escape(var_name)}=([^\s\\]+)", content)
    assert match is not None, f"Falta definir {var_name} en Dockerfile."
    return match.group(1)


def test_dockerfile_define_rutas_de_cache_fuera_de_app() -> None:
    """El caché de Hugging Face / SentenceTransformers vive fuera de /app y comparte el mismo hub."""
    dockerfile = DOCKERFILE_PATH.read_text(encoding="utf-8")

    hf_home = _extract_dockerfile_env(dockerfile, "HF_HOME")
    hf_hub_cache = _extract_dockerfile_env(dockerfile, "HF_HUB_CACHE")
    st_home = _extract_dockerfile_env(dockerfile, "SENTENCE_TRANSFORMERS_HOME")

    for path in (hf_home, hf_hub_cache, st_home):
        assert path.startswith("/")
        assert path != "/app" and not path.startswith("/app/")

    assert hf_hub_cache == f"{hf_home}/hub"
    assert st_home == hf_hub_cache


def test_dockerfile_precarga_modelo_por_defecto_antes_de_copy_app() -> None:
    """Dockerfile precarga el modelo por defecto después de pip install y antes de COPY . ."""
    dockerfile = DOCKERFILE_PATH.read_text(encoding="utf-8")
    default_model = Settings.model_fields["embedding_model"].default

    assert f"ARG EMBEDDING_MODEL={default_model}" in dockerfile

    pip_install_pos = dockerfile.find("pip install --no-cache-dir -r requirements.txt")
    preload_pos = dockerfile.find("SentenceTransformer(os.environ['EMBEDDING_MODEL'])")
    copy_app_pos = dockerfile.find("COPY . .")

    assert pip_install_pos != -1
    assert preload_pos != -1
    assert copy_app_pos != -1
    assert pip_install_pos < preload_pos < copy_app_pos


def test_docker_compose_propaga_arg_embedding_model_y_no_pisa_cache() -> None:
    """docker-compose.yml pasa EMBEDDING_MODEL al build sin montar volúmenes sobre el caché."""
    compose = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
    dockerfile = DOCKERFILE_PATH.read_text(encoding="utf-8")
    default_model = Settings.model_fields["embedding_model"].default
    hf_home = _extract_dockerfile_env(dockerfile, "HF_HOME")

    assert f"EMBEDDING_MODEL: ${{EMBEDDING_MODEL:-{default_model}}}" in compose
    assert ".:/app" in compose
    assert f":{hf_home}" not in compose
