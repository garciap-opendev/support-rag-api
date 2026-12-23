"""Tests unitarios para el CLI `app.scripts.crear_usuario`."""

from unittest.mock import MagicMock

import pytest

from app.models import Cliente, Usuario
from app.scripts import crear_usuario as script_usuario
from app.services import usuarios as servicio_usuarios
from app.services.usuarios import hashear_password, verificar_password

_ITER_TEST = 1_000


@pytest.fixture(autouse=True)
def _acelerar_pbkdf2(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reduce iteraciones de PBKDF2 en tests unitarios del script CLI."""
    monkeypatch.setattr(servicio_usuarios, "PBKDF2_ITERACIONES", _ITER_TEST)


def test_crear_usuario_exitoso_normaliza_y_nunca_imprime_clave_ni_hash(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Crea un usuario nuevo en minúsculas y sin espacios sin imprimir clave ni hash."""
    clave_secreta = "MiClaveMuySegura-2026"
    respuestas_getpass = iter([clave_secreta, clave_secreta])
    monkeypatch.setattr(
        script_usuario.getpass, "getpass", lambda _prompt="": next(respuestas_getpass)
    )

    db = MagicMock()
    db.scalar.return_value = None
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    monkeypatch.setattr(script_usuario, "SessionLocal", lambda: db)

    codigo = script_usuario.main(["--usuario", "  Ana  ", "--cliente", " omint "])

    salida = capsys.readouterr()
    assert codigo == 0
    assert salida.err == ""
    assert "ana" in salida.out
    assert "omint" in salida.out

    db.add.assert_called_once()
    creado: Usuario = db.add.call_args.args[0]
    assert creado.usuario == "ana"
    assert creado.cliente_id == "omint"
    assert creado.activo is True
    assert verificar_password(clave_secreta, creado.password_hash) is True
    db.commit.assert_called_once()
    db.close.assert_called_once()

    assert clave_secreta not in salida.out
    assert clave_secreta not in salida.err
    assert creado.password_hash not in salida.out
    assert creado.password_hash not in salida.err


def test_rechaza_password_corta_y_nunca_la_imprime(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Contraseñas de menos de 8 caracteres fallan con código != 0 sin tocar la base."""
    clave_corta = "corta7!"
    respuestas_getpass = iter([clave_corta, clave_corta])
    monkeypatch.setattr(
        script_usuario.getpass, "getpass", lambda _prompt="": next(respuestas_getpass)
    )

    db = MagicMock()
    db.scalar.return_value = None
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    monkeypatch.setattr(script_usuario, "SessionLocal", lambda: db)

    codigo = script_usuario.main(["--usuario", "ana", "--cliente", "omint"])

    salida = capsys.readouterr()
    assert codigo != 0
    assert salida.out == ""
    assert "8" in salida.err
    assert clave_corta not in salida.err
    db.add.assert_not_called()
    db.commit.assert_not_called()
    db.close.assert_called_once()


def test_rechaza_passwords_que_no_coinciden_y_nunca_las_imprime(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Si las dos lecturas de `getpass` difieren, falla con código != 0 sin guardar."""
    clave_1 = "ClavePrimera-123"
    clave_2 = "ClaveSegunda-456"
    respuestas_getpass = iter([clave_1, clave_2])
    monkeypatch.setattr(
        script_usuario.getpass, "getpass", lambda _prompt="": next(respuestas_getpass)
    )

    db = MagicMock()
    db.scalar.return_value = None
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    monkeypatch.setattr(script_usuario, "SessionLocal", lambda: db)

    codigo = script_usuario.main(["--usuario", "ana", "--cliente", "omint"])

    salida = capsys.readouterr()
    assert codigo != 0
    assert salida.out == ""
    assert "coinciden" in salida.err
    assert clave_1 not in salida.err
    assert clave_2 not in salida.err
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    "cliente_en_db",
    [
        None,
        Cliente(id="fantasma", nombre="Fantasma", activo=False),
    ],
)
def test_rechaza_cliente_inexistente_o_inactivo_sin_pedir_password(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cliente_en_db: Cliente | None,
) -> None:
    """Valida el cliente activo antes de invocar `getpass`."""
    getpass_mock = MagicMock()
    monkeypatch.setattr(script_usuario.getpass, "getpass", getpass_mock)

    db = MagicMock()
    db.scalar.return_value = None
    db.get.return_value = cliente_en_db
    monkeypatch.setattr(script_usuario, "SessionLocal", lambda: db)

    codigo = script_usuario.main(["--usuario", "ana", "--cliente", "fantasma"])

    salida = capsys.readouterr()
    assert codigo != 0
    assert salida.out == ""
    assert "fantasma" in salida.err
    getpass_mock.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_rechaza_usuario_existente_sin_flag_actualizar(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Si el usuario ya existe y no se pasa `--actualizar`, falla con mensaje claro."""
    getpass_mock = MagicMock()
    monkeypatch.setattr(script_usuario.getpass, "getpass", getpass_mock)

    db = MagicMock()
    db.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hashear_password("clave-vieja", iteraciones=_ITER_TEST),
        cliente_id="omint",
        activo=True,
    )
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    monkeypatch.setattr(script_usuario, "SessionLocal", lambda: db)

    codigo = script_usuario.main(["--usuario", "ana", "--cliente", "omint"])

    salida = capsys.readouterr()
    assert codigo != 0
    assert salida.out == ""
    assert "ya existe" in salida.err
    assert "--actualizar" in salida.err
    getpass_mock.assert_not_called()
    db.commit.assert_not_called()


def test_actualizar_cambia_password_y_reactiva_usuario(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--actualizar` reemplaza el hash y reactiva un usuario existente."""
    hash_anterior = hashear_password("clave-anterior-123", iteraciones=_ITER_TEST)
    existente = Usuario(
        id=7,
        usuario="ana",
        password_hash=hash_anterior,
        cliente_id="omint",
        activo=False,
    )
    nueva_clave = "NuevaClaveSegura-789"
    respuestas_getpass = iter([nueva_clave, nueva_clave])
    monkeypatch.setattr(
        script_usuario.getpass, "getpass", lambda _prompt="": next(respuestas_getpass)
    )

    db = MagicMock()
    db.scalar.return_value = existente
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)
    monkeypatch.setattr(script_usuario, "SessionLocal", lambda: db)

    codigo = script_usuario.main(
        ["--usuario", "ana", "--cliente", "omint", "--actualizar"]
    )

    salida = capsys.readouterr()
    assert codigo == 0
    assert salida.err == ""
    assert existente.activo is True
    assert existente.password_hash != hash_anterior
    assert verificar_password(nueva_clave, existente.password_hash) is True
    assert nueva_clave not in salida.out
    assert existente.password_hash not in salida.out
    db.commit.assert_called_once()


def test_desactivar_marca_inactivo_sin_pedir_password(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--desactivar` desactiva al usuario sin llamar a `getpass`."""
    getpass_mock = MagicMock()
    monkeypatch.setattr(script_usuario.getpass, "getpass", getpass_mock)

    existente = Usuario(
        id=3,
        usuario="ana",
        password_hash=hashear_password("clave-actual-123", iteraciones=_ITER_TEST),
        cliente_id="omint",
        activo=True,
    )
    db = MagicMock()
    db.scalar.return_value = existente
    monkeypatch.setattr(script_usuario, "SessionLocal", lambda: db)

    codigo = script_usuario.main(["--usuario", "ana", "--desactivar"])

    salida = capsys.readouterr()
    assert codigo == 0
    assert salida.err == ""
    assert existente.activo is False
    getpass_mock.assert_not_called()
    db.commit.assert_called_once()


def test_desactivar_falla_si_usuario_no_existe(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--desactivar` sobre un usuario inexistente devuelve código != 0."""
    db = MagicMock()
    db.scalar.return_value = None
    monkeypatch.setattr(script_usuario, "SessionLocal", lambda: db)

    codigo = script_usuario.main(["--usuario", "no-existe", "--desactivar"])

    salida = capsys.readouterr()
    assert codigo != 0
    assert salida.out == ""
    assert "no-existe" in salida.err
    db.commit.assert_not_called()
