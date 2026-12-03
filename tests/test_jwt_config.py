"""Verifica la configuración y validación de JWT_SECRET y JWT_ALGORITHM."""

import logging
import warnings

import jwt
from pydantic import SecretStr, ValidationError
import pytest

from app.config import JWT_SECRET_MIN_LENGTH, Settings

_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_VALIDO_32 = "a" * JWT_SECRET_MIN_LENGTH
_SECRETO_VALIDO_LARGO = "clave-secreta-de-prueba-jwt-hs256-con-entropia-suficiente-123456"


def test_jwt_secret_es_obligatorio_sin_valor_por_defecto() -> None:
    """JWT_SECRET no define ningún valor por defecto inseguro ni hardcodeado."""
    campo = Settings.model_fields["jwt_secret"]
    assert campo.is_required() is True


def test_config_jwt_valida_con_algoritmo_por_defecto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con JWT_SECRET de al menos 32 bytes/caracteres y sin JWT_ALGORITHM usa HS256."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO_32)
    monkeypatch.delenv("JWT_ALGORITHM", raising=False)

    cfg = Settings(_env_file=None)

    assert isinstance(cfg.jwt_secret, SecretStr)
    assert cfg.jwt_secret.get_secret_value() == _SECRETO_VALIDO_32
    assert cfg.jwt_algorithm == "HS256"


def test_config_jwt_valida_con_algoritmo_hs256_explicito(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acepta JWT_ALGORITHM=HS256 explícito junto a un JWT_SECRET válido."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO_LARGO)
    monkeypatch.setenv("JWT_ALGORITHM", "HS256")

    cfg = Settings(_env_file=None)

    assert cfg.jwt_algorithm == "HS256"
    assert cfg.jwt_secret.get_secret_value() == _SECRETO_VALIDO_LARGO


def test_pyjwt_firma_y_verifica_con_config_hs256_sin_warnings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PyJWT firma y decodifica con la configuración HS256 sin advertencias de clave débil."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO_32)
    monkeypatch.delenv("JWT_ALGORITHM", raising=False)

    cfg = Settings(_env_file=None)
    payload = {"sub": "usuario-demo", "clienteId": "omint"}

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        token = jwt.encode(
            payload,
            cfg.jwt_secret.get_secret_value(),
            algorithm=cfg.jwt_algorithm,
        )
        decodificado = jwt.decode(
            token,
            cfg.jwt_secret.get_secret_value(),
            algorithms=[cfg.jwt_algorithm],
        )

    assert decodificado == payload


def test_jwt_secret_faltante_falla(monkeypatch: pytest.MonkeyPatch) -> None:
    """Si falta JWT_SECRET en el entorno, cargar Settings falla de forma clara."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.delenv("JWT_SECRET", raising=False)

    with pytest.raises(ValidationError, match="jwt_secret"):
        Settings(_env_file=None)


@pytest.mark.parametrize("secreto_vacio", ["", "   ", "\t\n  ", " " * 40])
def test_jwt_secret_vacio_o_solo_espacios_falla(
    monkeypatch: pytest.MonkeyPatch,
    secreto_vacio: str,
) -> None:
    """JWT_SECRET vacío o compuesto solo por espacios es rechazado."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", secreto_vacio)

    with pytest.raises(ValidationError, match="JWT_SECRET no puede estar vacío"):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "secreto_corto",
    [
        "secreto-corto",
        "a" * (JWT_SECRET_MIN_LENGTH - 1),
        " " * 30 + "ab",
        "á" * 20,
    ],
)
def test_jwt_secret_demasiado_corto_falla(
    monkeypatch: pytest.MonkeyPatch,
    secreto_corto: str,
) -> None:
    """JWT_SECRET menor al mínimo seguro de 32 caracteres/bytes es rechazado."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", secreto_corto)

    with pytest.raises(ValidationError, match="al menos 32 caracteres/bytes"):
        Settings(_env_file=None)


@pytest.mark.parametrize("algoritmo_invalido", ["", "   ", "none", "RS256", "HS512"])
def test_jwt_algorithm_invalido_falla(
    monkeypatch: pytest.MonkeyPatch,
    algoritmo_invalido: str,
) -> None:
    """Solo se permite HS256 como algoritmo JWT configurado."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO_32)
    monkeypatch.setenv("JWT_ALGORITHM", algoritmo_invalido)

    with pytest.raises(ValidationError, match="HS256"):
        Settings(_env_file=None)


def test_jwt_secret_no_se_expone_en_excepcion_de_validacion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si falla la validación de JWT_SECRET, el secreto real nunca aparece en la excepción."""
    secreto_sensible_corto = "secreto-privado-no-filtrar-99"
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", secreto_sensible_corto)

    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None)

    assert secreto_sensible_corto not in str(exc_info.value)
    assert secreto_sensible_corto not in repr(exc_info.value)
    assert secreto_sensible_corto not in str(exc_info.value.errors())


def test_jwt_secret_no_se_expone_en_representacion_serializacion_ni_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """El valor de JWT_SECRET nunca se expone en str/repr, model_dump ni logs."""
    secreto_sensible = "super-secreto-jwt-confidencial-que-nunca-debe-loguearse-2026"
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", secreto_sensible)

    cfg = Settings(_env_file=None)

    assert secreto_sensible not in repr(cfg)
    assert secreto_sensible not in str(cfg)
    assert secreto_sensible not in str(cfg.jwt_secret)
    assert secreto_sensible not in repr(cfg.jwt_secret)
    assert secreto_sensible not in str(cfg.model_dump())
    assert secreto_sensible not in cfg.model_dump_json()

    logger = logging.getLogger("tests.test_jwt_config")
    with caplog.at_level(logging.DEBUG, logger="tests.test_jwt_config"):
        logger.info("Configuración cargada: %s", cfg)
        logger.debug("Detalle jwt_secret=%s repr=%r", cfg.jwt_secret, cfg.jwt_secret)

    assert secreto_sensible not in caplog.text
