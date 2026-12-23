"""Tests unitarios para el modelo `Usuario` y el servicio `app.services.usuarios`."""

import base64
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Boolean, DateTime, Integer, String

from app.models import Cliente, Usuario
from app.services import usuarios as servicio_usuarios
from app.services.usuarios import (
    PBKDF2_ITERACIONES,
    autenticar,
    hashear_password,
    normalizar_usuario,
    verificar_password,
)

_ITER_TEST = 1_000


def test_modelo_usuario_columnas_y_fk_a_clientes() -> None:
    """Verifica esquema de `usuarios` y clave foránea a `clientes.id`."""
    columnas = Usuario.__table__.columns
    assert Usuario.__tablename__ == "usuarios"

    assert columnas["id"].primary_key is True
    assert isinstance(columnas["id"].type, Integer)

    assert isinstance(columnas["usuario"].type, String)
    assert columnas["usuario"].nullable is False
    assert columnas["usuario"].unique is True

    assert isinstance(columnas["password_hash"].type, String)
    assert columnas["password_hash"].nullable is False

    assert isinstance(columnas["cliente_id"].type, String)
    assert columnas["cliente_id"].nullable is False
    fks = list(columnas["cliente_id"].foreign_keys)
    assert [fk.target_fullname for fk in fks] == ["clientes.id"]

    assert isinstance(columnas["activo"].type, Boolean)
    assert columnas["activo"].nullable is False
    assert columnas["activo"].server_default is not None

    assert isinstance(columnas["created_at"].type, DateTime)
    assert columnas["created_at"].type.timezone is True
    assert columnas["created_at"].nullable is False
    assert columnas["created_at"].server_default is not None


def test_hashear_password_default_600k_y_verificacion() -> None:
    """Sin pasar `iteraciones`, usa 600.000 iteraciones, sal de 16 bytes y verifica con compare_digest."""
    assert PBKDF2_ITERACIONES == 600_000

    hash_generado = hashear_password("ClaveSegura-2026!")
    partes = hash_generado.split("$")
    assert len(partes) == 4
    assert partes[0] == "pbkdf2_sha256"
    assert partes[1] == "600000"
    assert len(base64.b64decode(partes[2], validate=True)) == 16
    assert len(base64.b64decode(partes[3], validate=True)) == 32

    assert verificar_password("ClaveSegura-2026!", hash_generado) is True
    assert verificar_password("otra-clave-distinta", hash_generado) is False


def test_hashear_password_genera_sal_distinta_cada_vez() -> None:
    """Dos llamadas con la misma contraseña generan sales y hashes distintos."""
    hash_1 = hashear_password("misma-clave-123", iteraciones=_ITER_TEST)
    hash_2 = hashear_password("misma-clave-123", iteraciones=_ITER_TEST)

    assert hash_1 != hash_2
    assert hash_1.split("$")[2] != hash_2.split("$")[2]
    assert verificar_password("misma-clave-123", hash_1) is True
    assert verificar_password("misma-clave-123", hash_2) is True


@pytest.mark.parametrize(
    "hash_mal_formado",
    [
        "",
        "texto-plano-sin-formato",
        "pbkdf2_sha256$1000$solo-tres-partes",
        "pbkdf2_sha256$1000$a$b$extra",
        "bcrypt$1000$c2FsMTIzNDU2Nzg5MDEy$aGFzaA==",
        "pbkdf2_sha256$no-numero$c2FsMTIzNDU2Nzg5MDEy$aGFzaA==",
        "pbkdf2_sha256$0$c2FsMTIzNDU2Nzg5MDEy$aGFzaA==",
        "pbkdf2_sha256$-50$c2FsMTIzNDU2Nzg5MDEy$aGFzaA==",
        "pbkdf2_sha256$999999999$c2FsMTIzNDU2Nzg5MDEy$aGFzaA==",
        "pbkdf2_sha256$1000$***base64-invalido***$aGFzaA==",
        "pbkdf2_sha256$1000$$aGFzaA==",
        "pbkdf2_sha256$1000$c2FsMTIzNDU2Nzg5MDEy$Y29ydG8=",
        None,
    ],
)
def test_verificar_password_hash_mal_formado_devuelve_false_sin_lanzar(
    hash_mal_formado: object,
) -> None:
    """Cualquier hash corrupto o mal formado devuelve `False` sin lanzar excepción."""
    assert verificar_password("clave1234", hash_mal_formado) is False  # type: ignore[arg-type]


def test_normalizar_usuario_minusculas_y_rechaza_espacios() -> None:
    """Normaliza a minúsculas recortando bordes y rechaza espacios internos o vacíos."""
    assert normalizar_usuario("  Ana.Perez  ") == "ana.perez"

    for invalido in ("", "   ", "ana perez", "ana\tperez", "ana\nperez", "a" * 101):
        with pytest.raises(ValueError):
            normalizar_usuario(invalido)


def test_hash_senuelo_se_calcula_lazy_y_se_cachea(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El hash señuelo se calcula recién al primer uso y luego queda cacheado."""
    monkeypatch.setattr(servicio_usuarios, "PBKDF2_ITERACIONES", _ITER_TEST)
    monkeypatch.setattr(servicio_usuarios, "_cache_hash_senuelo", {})

    assert servicio_usuarios._cache_hash_senuelo == {}
    primero = servicio_usuarios._obtener_hash_senuelo()
    assert primero.startswith(f"pbkdf2_sha256${_ITER_TEST}$")
    assert servicio_usuarios._obtener_hash_senuelo() == primero


def test_autenticar_exitoso_normalizando_usuario(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Devuelve el `Usuario` cuando existe, está activo, la clave coincide y el cliente está activo."""
    monkeypatch.setattr(servicio_usuarios, "PBKDF2_ITERACIONES", _ITER_TEST)
    registro = Usuario(
        id=1,
        usuario="ana",
        password_hash=hashear_password("secreto-correcto", iteraciones=_ITER_TEST),
        cliente_id="omint",
        activo=True,
    )
    db = MagicMock()
    db.scalar.return_value = registro
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)

    autenticado = autenticar(db, "  ANA  ", "secreto-correcto")

    assert autenticado is registro
    db.get.assert_called_once_with(Cliente, "omint")


def test_autenticar_usuario_inexistente_ejecuta_hash_senuelo_y_devuelve_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si el usuario no existe, verifica igual contra el hash señuelo y devuelve `None`."""
    monkeypatch.setattr(servicio_usuarios, "PBKDF2_ITERACIONES", _ITER_TEST)
    monkeypatch.setattr(servicio_usuarios, "_cache_hash_senuelo", {})
    llamadas: list[tuple[str, str]] = []
    verificar_real = servicio_usuarios.verificar_password

    def _espia_verificar(password: str, hash_guardado: str) -> bool:
        llamadas.append((password, hash_guardado))
        return verificar_real(password, hash_guardado)

    monkeypatch.setattr(servicio_usuarios, "verificar_password", _espia_verificar)

    db = MagicMock()
    db.scalar.return_value = None

    assert autenticar(db, "inexistente", "cualquier-clave") is None
    assert len(llamadas) == 1
    assert llamadas[0][0] == "cualquier-clave"
    assert llamadas[0][1].startswith(f"pbkdf2_sha256${_ITER_TEST}$")
    db.get.assert_not_called()


def test_autenticar_clave_incorrecta_devuelve_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si la contraseña no coincide, devuelve `None`."""
    monkeypatch.setattr(servicio_usuarios, "PBKDF2_ITERACIONES", _ITER_TEST)
    db = MagicMock()
    db.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hashear_password("clave-real", iteraciones=_ITER_TEST),
        cliente_id="omint",
        activo=True,
    )
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)

    assert autenticar(db, "ana", "clave-erronea") is None
    db.get.assert_not_called()


def test_autenticar_usuario_inactivo_devuelve_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Si el usuario está inactivo, devuelve `None` incluso con la contraseña correcta."""
    monkeypatch.setattr(servicio_usuarios, "PBKDF2_ITERACIONES", _ITER_TEST)
    db = MagicMock()
    db.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hashear_password("clave-real", iteraciones=_ITER_TEST),
        cliente_id="omint",
        activo=False,
    )
    db.get.return_value = Cliente(id="omint", nombre="OMINT", activo=True)

    assert autenticar(db, "ana", "clave-real") is None
    db.get.assert_not_called()


@pytest.mark.parametrize(
    "cliente_en_db",
    [
        None,
        Cliente(id="omint", nombre="OMINT", activo=False),
    ],
)
def test_autenticar_cliente_inexistente_o_inactivo_devuelve_none(
    monkeypatch: pytest.MonkeyPatch,
    cliente_en_db: Cliente | None,
) -> None:
    """Si `obtener_cliente_activo` lanza `ClienteDesconocidoError`, `autenticar` devuelve `None`."""
    monkeypatch.setattr(servicio_usuarios, "PBKDF2_ITERACIONES", _ITER_TEST)
    db = MagicMock()
    db.scalar.return_value = Usuario(
        id=1,
        usuario="ana",
        password_hash=hashear_password("clave-real", iteraciones=_ITER_TEST),
        cliente_id="omint",
        activo=True,
    )
    db.get.return_value = cliente_en_db

    assert autenticar(db, "ana", "clave-real") is None
    db.get.assert_called_once_with(Cliente, "omint")
