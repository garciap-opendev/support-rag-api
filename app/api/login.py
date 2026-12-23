"""Endpoint público `POST /api/login` que autentica usuarios y emite JWT HS256."""

import logging
import time
from typing import Literal

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.errors import ApiError, ErrorCode
from app.schemas import LoginRequest, LoginResponse
from app.scripts.generar_token import generar_token
from app.services.clientes import ClienteDesconocidoError
from app.services.usuarios import autenticar

logger = logging.getLogger(__name__)

_MAX_USUARIO_LOG_LEN = 32
MENSAJE_LOGIN_INVALIDO = "Usuario o contraseña incorrectos."

router = APIRouter(prefix="/api", tags=["login"])


def _recortar_usuario_log(usuario: str) -> str:
    """Normaliza y recorta el nombre de usuario en un único token seguro para logs."""
    limpio = "".join(
        ch if (ch.isprintable() and not ch.isspace()) else "_"
        for ch in usuario.strip().lower()
    )
    if not limpio:
        return "-"
    if len(limpio) > _MAX_USUARIO_LOG_LEN:
        return f"{limpio[:_MAX_USUARIO_LOG_LEN]}..."
    return limpio


def _log_login(
    *,
    usuario_log: str,
    resultado: Literal["ok", "invalido"],
    duracion_ms: float,
) -> None:
    """Registra una línea por intento de login sin incluir nunca la contraseña ni el token."""
    nivel = logging.INFO if resultado == "ok" else logging.WARNING
    logger.log(
        nivel,
        "Login usuario=%s resultado=%s duracion_ms=%.2f",
        usuario_log,
        resultado,
        duracion_ms,
    )


@router.post("/login", response_model=LoginResponse)
def login(
    cuerpo: LoginRequest,
    db: Session = Depends(get_db),
) -> LoginResponse:
    """Autentica usuario y contraseña y devuelve un JWT Bearer válido para su cliente."""
    inicio = time.perf_counter()
    usuario_log = _recortar_usuario_log(cuerpo.usuario)

    registro = autenticar(db, cuerpo.usuario, cuerpo.password)
    if registro is None:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_login(
            usuario_log=usuario_log,
            resultado="invalido",
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            ErrorCode.LOGIN_INVALID,
            MENSAJE_LOGIN_INVALIDO,
        )

    try:
        token = generar_token(db, registro.cliente_id, horas=settings.login_horas)
    except ClienteDesconocidoError:
        duracion_ms = (time.perf_counter() - inicio) * 1000
        _log_login(
            usuario_log=usuario_log,
            resultado="invalido",
            duracion_ms=duracion_ms,
        )
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            ErrorCode.LOGIN_INVALID,
            MENSAJE_LOGIN_INVALIDO,
        ) from None

    duracion_ms = (time.perf_counter() - inicio) * 1000
    _log_login(
        usuario_log=usuario_log,
        resultado="ok",
        duracion_ms=duracion_ms,
    )
    return LoginResponse(
        token=token,
        tipo="Bearer",
        expiraEn=settings.login_horas * 3600,
        usuario=registro.usuario,
        clienteId=registro.cliente_id,
    )
