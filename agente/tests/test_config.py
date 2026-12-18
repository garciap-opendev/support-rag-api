"""Pruebas de validación de `config.Settings`."""

from pydantic import ValidationError
import pytest

from config import Settings
from helpers import JWT_SECRET_TEST


def _crear_settings(**kwargs: object) -> Settings:
    """Instancia `Settings` sin leer `.env` del disco."""
    base: dict[str, object] = {
        "_env_file": None,
        "jwt_secret": JWT_SECRET_TEST,
        "jwt_algorithm": "HS256",
        "fragmentos_backend": "fake",
        "llm_provider": "fake",
        "llm_base_url": "",
        "llm_model": "",
        "llm_api_key": "",
    }
    base.update(kwargs)
    return Settings(**base)  # type: ignore[arg-type]


def test_jwt_secret_corto_falla_sin_exponer_valor() -> None:
    secreto_corto = "secreto-corto-12345"
    with pytest.raises(ValidationError) as exc_info:
        _crear_settings(jwt_secret=secreto_corto)

    texto_error = str(exc_info.value)
    assert "32" in texto_error
    assert secreto_corto not in texto_error


def test_jwt_secret_vacio_falla() -> None:
    with pytest.raises(ValidationError) as exc_info:
        _crear_settings(jwt_secret="   ")

    assert "JWT_SECRET" in str(exc_info.value)


def test_jwt_algorithm_invalido_falla() -> None:
    with pytest.raises(ValidationError) as exc_info:
        _crear_settings(jwt_algorithm="none")

    assert "HS256" in str(exc_info.value)


@pytest.mark.parametrize(
    ("base_url", "modelo", "api_key", "esperadas"),
    [
        ("", "", "", ["LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"]),
        ("", "modelo-x", "clave-super-secreta-test", ["LLM_BASE_URL"]),
        ("https://api.ejemplo.test/v1", "", "clave-super-secreta-test", ["LLM_MODEL"]),
        ("https://api.ejemplo.test/v1", "modelo-x", "   ", ["LLM_API_KEY"]),
    ],
)
def test_llm_openai_exige_variables_obligatorias_sin_mostrar_valores(
    base_url: str,
    modelo: str,
    api_key: str,
    esperadas: list[str],
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        _crear_settings(
            llm_provider="openai",
            llm_base_url=base_url,
            llm_model=modelo,
            llm_api_key=api_key,
        )

    mensaje = str(exc_info.value)
    for nombre in esperadas:
        assert nombre in mensaje
    assert "clave-super-secreta-test" not in mensaje


def test_llm_openai_completo_oculta_api_key_en_str_y_repr() -> None:
    clave = "sk-test-valor-que-no-debe-verse"
    cfg = _crear_settings(
        llm_provider="openai",
        llm_base_url="https://api.ejemplo.test/v1",
        llm_model="gemini-flash-lite-latest",
        llm_api_key=clave,
    )
    assert clave not in str(cfg.llm_api_key)
    assert clave not in repr(cfg)
