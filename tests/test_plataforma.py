"""Tests para la pantalla HTML `GET /plataforma` y la variable `PLATAFORMA_HABILITADA`."""

import re

from fastapi.testclient import TestClient
import pytest

from app.config import JWT_SECRET_MIN_LENGTH, Settings, settings
from app.main import app

_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_VALIDO = "a" * JWT_SECRET_MIN_LENGTH


def _cliente_sin_lifespan() -> TestClient:
    """Devuelve TestClient sin context manager para no disparar lifespan ni init_db."""
    return TestClient(app)


def test_settings_plataforma_habilitada_default_es_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin `PLATAFORMA_HABILITADA` en el entorno, `plataforma_habilitada` vale `False`."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.delenv("PLATAFORMA_HABILITADA", raising=False)

    cfg = Settings(_env_file=None)
    assert cfg.plataforma_habilitada is False

    monkeypatch.setenv("PLATAFORMA_HABILITADA", "true")
    assert Settings(_env_file=None).plataforma_habilitada is True


def test_plataforma_deshabilitada_responde_404_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con `plataforma_habilitada=False`, `GET /plataforma` responde 404 `NOT_FOUND`."""
    monkeypatch.setattr(settings, "plataforma_habilitada", False)

    respuesta = _cliente_sin_lifespan().get("/plataforma")

    assert respuesta.status_code == 404
    cuerpo = respuesta.json()
    assert cuerpo["error"] == "NOT_FOUND"
    assert isinstance(cuerpo["mensaje"], str) and cuerpo["mensaje"]


def test_plataforma_habilitada_responde_200_html_y_no_figura_en_openapi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con `plataforma_habilitada=True`, sirve HTML UTF-8 y queda fuera de OpenAPI."""
    monkeypatch.setattr(settings, "plataforma_habilitada", True)
    cliente = _cliente_sin_lifespan()

    respuesta = cliente.get("/plataforma")
    assert respuesta.status_code == 200
    content_type = respuesta.headers["content-type"].lower()
    assert content_type.startswith("text/html")
    assert "charset=utf-8" in content_type

    openapi = cliente.get("/openapi.json")
    assert openapi.status_code == 200
    assert "/plataforma" not in openapi.json().get("paths", {})


def test_plataforma_sin_recursos_externos_ni_inner_html(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La pantalla no carga CDNs externos ni usa `innerHTML` u otras inserciones HTML inseguras."""
    monkeypatch.setattr(settings, "plataforma_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/plataforma")
    assert respuesta.status_code == 200
    html = respuesta.text

    assert (
        re.search(r"""(?:src|href)\s*=\s*["']?\s*https?://""", html, re.IGNORECASE)
        is None
    )
    for prohibido in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert prohibido not in html
        assert prohibido.lower() not in html.lower()

    for almacenamiento_no_usado in ("localStorage", "document.cookie"):
        assert almacenamiento_no_usado not in html

    assert "textContent" in html
    assert "sessionStorage" in html


def test_plataforma_incluye_vistas_login_chat_y_manejo_de_sesion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifica vistas de login y chat, llamada a `/api/chat` y expiración de sesión."""
    monkeypatch.setattr(settings, "plataforma_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/plataforma")
    assert respuesta.status_code == 200
    html = respuesta.text

    assert 'id="login-view"' in html
    assert 'id="chat-view" class="chat-view hidden"' in html
    assert "/api/login" in html
    assert "/api/chat" in html
    assert "USAR_API_CHAT" not in html
    assert "responderSimulado" not in html
    assert "Nueva conversación" in html
    assert "Cerrar sesión" in html
    assert "escribiendo…" in html
    assert "Fuentes" in html
    assert "Su sesión venció. Vuelva a ingresar." in html
    assert "TOKEN_EXPIRED" in html
    assert "TOKEN_INVALID" in html
    assert "TOKEN_MISSING" in html


def test_plataforma_descarta_respuestas_pendientes_al_cerrar_sesion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifica que al cerrar sesión se invalide cualquier envío pendiente."""
    monkeypatch.setattr(settings, "plataforma_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/plataforma")
    assert respuesta.status_code == 200
    html = respuesta.text

    assert "descartarEnvioPendiente" in html
    assert "idEnvio !== envioActual" in html
