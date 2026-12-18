"""Tests unitarios para el CLI `app.scripts.generar_token`."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from app.auth import decodificar_token_jwt, validar_authorization_bearer
from app.config import settings
from app.models import Cliente
from app.scripts import generar_token as script_token
from app.services.clientes import ClienteDesconocidoError


def test_generar_token_valido_para_cliente_activo() -> None:
    """Genera un JWT HS256 válido con clienteId y exp según las horas solicitadas."""
    db = MagicMock()
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    ahora = datetime.now(UTC)

    token = script_token.generar_token(db, " omint ", horas=8, ahora=ahora)

    payload = decodificar_token_jwt(token)
    assert payload["clienteId"] == "omint"
    assert payload["exp"] == int((ahora + timedelta(hours=8)).timestamp())
    assert validar_authorization_bearer(f"Bearer {token}") == "omint"
    db.get.assert_called_once_with(Cliente, "omint")


def test_generar_token_rechaza_cliente_inexistente_o_inactivo() -> None:
    """Falla con ClienteDesconocidoError si el cliente no existe o está inactivo."""
    db_vacia = MagicMock()
    db_vacia.get.return_value = None
    with pytest.raises(ClienteDesconocidoError):
        script_token.generar_token(db_vacia, "no-existe", horas=8)

    db_inactivo = MagicMock()
    db_inactivo.get.return_value = Cliente(id="viejo", nombre="Viejo", activo=False)
    with pytest.raises(ClienteDesconocidoError):
        script_token.generar_token(db_inactivo, "viejo", horas=8)


@pytest.mark.parametrize("horas_invalidas", [0, -1, -24, 169, 500])
def test_generar_token_rechaza_horas_fuera_de_rango(horas_invalidas: int) -> None:
    """Horas menores a 1 o mayores a 168 fallan sin consultar la base."""
    db = MagicMock()
    with pytest.raises(ValueError, match="168"):
        script_token.generar_token(db, "omint", horas=horas_invalidas)
    db.get.assert_not_called()


def test_cli_imprime_solo_el_token_con_default_8_horas(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Con --cliente activo sin --horas usa default 8 h e imprime únicamente el JWT."""
    db = MagicMock()
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    monkeypatch.setattr(script_token, "SessionLocal", lambda: db)
    antes = datetime.now(UTC)

    codigo = script_token.main(["--cliente", "omint"])

    despues = datetime.now(UTC)
    salida = capsys.readouterr()
    assert codigo == 0
    assert salida.err == ""
    lineas = salida.out.splitlines()
    assert len(lineas) == 1
    token = lineas[0]
    payload = decodificar_token_jwt(token)
    assert payload["clienteId"] == "omint"
    assert int((antes + timedelta(hours=8)).timestamp()) <= payload["exp"]
    assert payload["exp"] <= int((despues + timedelta(hours=8)).timestamp()) + 1
    db.close.assert_called_once()


def test_cli_acepta_maximo_168_horas(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--horas 168 (7 días) es el techo válido."""
    db = MagicMock()
    db.get.return_value = Cliente(id="demo", nombre="Demo", activo=True)
    monkeypatch.setattr(script_token, "SessionLocal", lambda: db)

    codigo = script_token.main(["--cliente", "demo", "--horas", "168"])

    salida = capsys.readouterr()
    assert codigo == 0
    assert salida.err == ""
    payload = decodificar_token_jwt(salida.out.strip())
    assert payload["clienteId"] == "demo"
    db.close.assert_called_once()


def test_cli_falla_con_cliente_inexistente(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Cliente inexistente devuelve código != 0, nada en stdout y mensaje claro en stderr."""
    db = MagicMock()
    db.get.return_value = None
    monkeypatch.setattr(script_token, "SessionLocal", lambda: db)

    codigo = script_token.main(["--cliente", "fantasma"])

    salida = capsys.readouterr()
    assert codigo != 0
    assert salida.out == ""
    assert "fantasma" in salida.err
    assert settings.jwt_secret.get_secret_value() not in salida.err
    db.close.assert_called_once()


def test_cli_falla_con_cliente_inactivo(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Cliente inactivo devuelve código != 0 y error claro en stderr."""
    db = MagicMock()
    db.get.return_value = Cliente(id="viejo", nombre="Viejo", activo=False)
    monkeypatch.setattr(script_token, "SessionLocal", lambda: db)

    codigo = script_token.main(["--cliente", "viejo"])

    salida = capsys.readouterr()
    assert codigo != 0
    assert salida.out == ""
    assert "viejo" in salida.err
    db.close.assert_called_once()


@pytest.mark.parametrize("horas_arg", ["0", "-5", "169"])
def test_cli_falla_con_horas_fuera_de_rango_sin_abrir_db(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    horas_arg: str,
) -> None:
    """--horas fuera de [1, 168] devuelve código != 0 antes de abrir sesión DB."""
    session_factory = MagicMock()
    monkeypatch.setattr(script_token, "SessionLocal", session_factory)

    codigo = script_token.main(["--cliente", "omint", "--horas", horas_arg])

    salida = capsys.readouterr()
    assert codigo != 0
    assert salida.out == ""
    assert "168" in salida.err
    session_factory.assert_not_called()


def test_cli_error_de_base_no_expone_secretos(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Si falla la consulta a la base, devuelve código != 0 sin exponer credenciales."""
    db = MagicMock()
    db.get.side_effect = OperationalError("SELECT 1", {}, Exception("conn failed"))
    monkeypatch.setattr(script_token, "SessionLocal", lambda: db)

    codigo = script_token.main(["--cliente", "omint"])

    salida = capsys.readouterr()
    assert codigo != 0
    assert salida.out == ""
    assert "base de datos" in salida.err
    assert settings.database_url not in salida.err
    assert settings.jwt_secret.get_secret_value() not in salida.err
    db.close.assert_called_once()
