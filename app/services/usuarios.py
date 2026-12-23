"""Hashing de contraseñas con PBKDF2-SHA256 y autenticación de usuarios."""

import base64
import binascii
import hashlib
import hmac
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Usuario
from app.services.clientes import ClienteDesconocidoError, obtener_cliente_activo

PBKDF2_ALGORITMO = "pbkdf2_sha256"
PBKDF2_HASH_NAME = "sha256"
PBKDF2_ITERACIONES = 600_000
PBKDF2_MAX_ITERACIONES = 10_000_000
PBKDF2_SAL_BYTES = 16
PBKDF2_DIGEST_BYTES = 32

MAX_USUARIO_LEN = 100
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 200

_cache_hash_senuelo: dict[int, str] = {}


def _tiene_caracteres_control(texto: str) -> bool:
    """Indica si el texto contiene caracteres de control ASCII o C1."""
    return any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in texto)


def normalizar_usuario(usuario: str) -> str:
    """Normaliza un nombre de usuario (minúsculas y sin espacios en los extremos) y lo valida."""
    if not isinstance(usuario, str):
        raise ValueError("El nombre de usuario debe ser texto.")
    limpio = usuario.strip().lower()
    if not limpio:
        raise ValueError("El nombre de usuario no puede estar vacío.")
    if len(limpio) > MAX_USUARIO_LEN:
        raise ValueError(
            f"El nombre de usuario supera el máximo de {MAX_USUARIO_LEN} caracteres."
        )
    if _tiene_caracteres_control(limpio):
        raise ValueError("El nombre de usuario no puede contener caracteres de control.")
    if any(ch.isspace() for ch in limpio):
        raise ValueError("El nombre de usuario no puede contener espacios.")
    return limpio


def hashear_password(password: str, iteraciones: int = PBKDF2_ITERACIONES) -> str:
    """Genera un hash PBKDF2-SHA256 con sal aleatoria de 16 bytes.

    Formato: `pbkdf2_sha256$<iteraciones>$<sal_b64>$<hash_b64>`.
    """
    if not isinstance(password, str) or not password:
        raise ValueError("La contraseña no puede estar vacía.")
    if isinstance(iteraciones, bool) or not isinstance(iteraciones, int) or iteraciones < 1:
        raise ValueError("Las iteraciones deben ser un entero positivo.")

    sal = secrets.token_bytes(PBKDF2_SAL_BYTES)
    derivado = hashlib.pbkdf2_hmac(
        PBKDF2_HASH_NAME,
        password.encode("utf-8"),
        sal,
        iteraciones,
    )
    sal_b64 = base64.b64encode(sal).decode("ascii")
    hash_b64 = base64.b64encode(derivado).decode("ascii")
    return f"{PBKDF2_ALGORITMO}${iteraciones}${sal_b64}${hash_b64}"


def verificar_password(password: str, hash_guardado: str) -> bool:
    """Verifica una contraseña contra un hash PBKDF2-SHA256 usando `hmac.compare_digest`.

    Nunca lanza excepción ante un hash mal formado: devuelve `False`.
    """
    if not isinstance(password, str) or not isinstance(hash_guardado, str):
        return False

    partes = hash_guardado.split("$")
    if len(partes) != 4:
        return False

    algoritmo, iter_texto, sal_b64, hash_b64 = partes
    if algoritmo != PBKDF2_ALGORITMO:
        return False
    if not iter_texto.isascii() or not iter_texto.isdigit():
        return False

    iteraciones = int(iter_texto)
    if iteraciones < 1 or iteraciones > PBKDF2_MAX_ITERACIONES:
        return False

    try:
        sal = base64.b64decode(sal_b64, validate=True)
        esperado = base64.b64decode(hash_b64, validate=True)
    except (binascii.Error, ValueError):
        return False

    if not sal or len(esperado) != PBKDF2_DIGEST_BYTES:
        return False

    calculado = hashlib.pbkdf2_hmac(
        PBKDF2_HASH_NAME,
        password.encode("utf-8"),
        sal,
        iteraciones,
    )
    return hmac.compare_digest(calculado, esperado)


def _obtener_hash_senuelo() -> str:
    """Calcula y cachea de forma lazy un hash señuelo para intentos con usuario inexistente."""
    iteraciones = PBKDF2_ITERACIONES
    hash_senuelo = _cache_hash_senuelo.get(iteraciones)
    if hash_senuelo is None:
        hash_senuelo = hashear_password(
            secrets.token_urlsafe(32),
            iteraciones=iteraciones,
        )
        _cache_hash_senuelo[iteraciones] = hash_senuelo
    return hash_senuelo


def autenticar(db: Session, usuario: str, password: str) -> Usuario | None:
    """Autentica un usuario verificando existencia, estado activo, contraseña y cliente activo.

    Si el usuario no existe (o tiene formato inválido), verifica igual contra un hash señuelo
    para evitar diferencias de tiempo que revelen qué usuarios existen.
    """
    if not isinstance(usuario, str) or not isinstance(password, str):
        verificar_password(
            password if isinstance(password, str) else "",
            _obtener_hash_senuelo(),
        )
        return None

    try:
        usuario_limpio = normalizar_usuario(usuario)
    except ValueError:
        verificar_password(password, _obtener_hash_senuelo())
        return None

    registro = db.scalar(select(Usuario).where(Usuario.usuario == usuario_limpio))
    if registro is None:
        verificar_password(password, _obtener_hash_senuelo())
        return None

    clave_valida = verificar_password(password, registro.password_hash)
    if not clave_valida or not registro.activo:
        return None

    try:
        obtener_cliente_activo(db, registro.cliente_id)
    except ClienteDesconocidoError:
        return None

    return registro
