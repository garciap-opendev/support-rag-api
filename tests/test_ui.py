"""Tests para la página HTML de prueba GET /ui y su flag UI_HABILITADA (M2-21)."""

import re

from fastapi.testclient import TestClient
import pytest

from app.config import JWT_SECRET_MIN_LENGTH, Settings, settings
from app.main import app
from app.services.evidencia import MotivoEvidencia

_DATABASE_URL_TEST = "postgresql+psycopg://test:test@localhost:5432/test"
_SECRETO_VALIDO = "a" * JWT_SECRET_MIN_LENGTH


def _cliente_sin_lifespan() -> TestClient:
    """Devuelve TestClient sin context manager para no disparar lifespan ni init_db."""
    return TestClient(app)


def test_ui_deshabilitada_responde_404_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con ui_habilitada=False, GET /ui responde 404 con el formato estándar NOT_FOUND."""
    monkeypatch.setattr(settings, "ui_habilitada", False)

    respuesta = _cliente_sin_lifespan().get("/ui")

    assert respuesta.status_code == 404
    cuerpo = respuesta.json()
    assert cuerpo["error"] == "NOT_FOUND"
    assert isinstance(cuerpo["mensaje"], str) and cuerpo["mensaje"]


def test_ui_habilitada_devuelve_html_con_consulta_y_bearer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Con ui_habilitada=True, GET /ui responde 200 text/html con el flujo de consulta."""
    monkeypatch.setattr(settings, "ui_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/ui")

    assert respuesta.status_code == 200
    content_type = respuesta.headers["content-type"].lower()
    assert content_type.startswith("text/html")
    assert "charset=utf-8" in content_type

    html = respuesta.text
    assert "/api/query" in html
    assert "Authorization" in html
    assert "Bearer" in html
    assert 'value="20"' in html


def test_ui_guardia_sin_recursos_externos_ni_insercion_html_insegura(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El HTML servido no referencia recursos externos ni usa APIs peligrosas de inserción DOM."""
    monkeypatch.setattr(settings, "ui_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/ui")

    assert respuesta.status_code == 200
    html = respuesta.text

    assert (
        re.search(r"""(?:src|href)\s*=\s*["']?\s*https?://""", html, re.IGNORECASE)
        is None
    )
    for prohibido in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert prohibido not in html
        assert prohibido.lower() not in html.lower()

    for almacenamiento in ("localStorage", "sessionStorage", "document.cookie"):
        assert almacenamiento not in html


def test_ui_contiene_seccion_evidencia_y_mensajes_vacia(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El HTML incluye la sección de evidencia por id y los dos mensajes de evidencia vacía."""
    monkeypatch.setattr(settings, "ui_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/ui")

    assert respuesta.status_code == 200
    html = respuesta.text

    assert 'id="evidence-section"' in html
    assert "Evidencia seleccionada (lo que recibe el LLM):" in html
    assert "No se envía evidencia al LLM porque la evidencia no alcanza." in html
    assert "Ningún fragmento superó los filtros de evidencia." in html
    assert "En evidencia" in html
    assert "MVP3" not in html


def test_ui_tiene_texto_legible_para_cada_motivo_evidencia(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cada valor de MotivoEvidencia tiene su texto legible mapeado en el HTML de /ui."""
    monkeypatch.setattr(settings, "ui_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/ui")

    assert respuesta.status_code == 200
    html = respuesta.text

    for motivo in MotivoEvidencia:
        patron = rf"""["']?{re.escape(motivo.value)}["']?\s*:\s*["']([^"']+)["']"""
        coincidencia = re.search(patron, html)
        assert coincidencia is not None, (
            f"Falta texto legible para MotivoEvidencia.{motivo.name} ({motivo.value})"
        )
        texto_legible = coincidencia.group(1).strip()
        assert texto_legible
        assert texto_legible != motivo.value


def test_settings_ui_habilitada_default_es_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin UI_HABILITADA en el entorno, Settings deja ui_habilitada en False."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.delenv("UI_HABILITADA", raising=False)

    cfg = Settings(_env_file=None)

    assert cfg.ui_habilitada is False


def test_settings_ui_habilitada_acepta_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """UI_HABILITADA=true activa ui_habilitada en Settings."""
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL_TEST)
    monkeypatch.setenv("JWT_SECRET", _SECRETO_VALIDO)
    monkeypatch.setenv("UI_HABILITADA", "true")

    cfg = Settings(_env_file=None)

    assert cfg.ui_habilitada is True


def test_ui_no_aparece_en_openapi(monkeypatch: pytest.MonkeyPatch) -> None:
    """GET /ui está excluido del schema OpenAPI incluso cuando ui_habilitada=True."""
    monkeypatch.setattr(settings, "ui_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/openapi.json")

    assert respuesta.status_code == 200
    esquema = respuesta.json()
    assert "/ui" not in esquema.get("paths", {})


def test_ui_formatear_origen_muestra_pagina_para_pdf_de_repos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """En resultados de repos (GitHub o GitLab), /ui muestra 'página' para .pdf y 'sección' para .md."""
    monkeypatch.setattr(settings, "ui_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/ui")

    assert respuesta.status_code == 200
    html = respuesta.text

    inicio = html.index('if (item.source && item.source !== "upload")')
    llave_inicio = html.index("{", inicio)
    profundidad = 0
    fin = llave_inicio
    for idx in range(llave_inicio, len(html)):
        if html[idx] == "{":
            profundidad += 1
        elif html[idx] == "}":
            profundidad -= 1
            if profundidad == 0:
                fin = idx
                break
    bloque_github = html[llave_inicio : fin + 1]

    assert "item.path" in bloque_github
    assert "item.filename" in bloque_github
    assert '.endsWith(".pdf")' in bloque_github
    assert '"página "' in bloque_github
    assert '"sección "' in bloque_github
    assert "origenTexto.textContent = formatearOrigen(item);" in html


def test_ui_contiene_columnas_lado_a_lado_y_flujo_agente(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El HTML incluye las dos columnas, llama a /api/responder y ya no pide URL del agente."""
    monkeypatch.setattr(settings, "ui_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/ui")

    assert respuesta.status_code == 200
    html = respuesta.text

    assert "/api/responder" in html
    assert "evidenceIds" in html
    assert "inventedCitations" in html
    assert 'id="columna-api"' in html
    assert 'id="columna-agente"' in html
    assert "Modelo 1 (API)" in html
    assert "Sistema 2 (agente)" in html
    assert 'id="agent-url"' not in html
    assert "localhost:8001" not in html
    assert "dura 30 minutos" not in html
    assert "No se llamó al modelo: la evidencia no alcanza." in html
    assert "Generando respuesta…" in html
    assert "AbortController" in html


def test_ui_tiene_texto_legible_para_errores_del_agente(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Los códigos de error del agente y del proxy tienen su texto legible mapeado en /ui."""
    monkeypatch.setattr(settings, "ui_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/ui")

    assert respuesta.status_code == 200
    html = respuesta.text

    for codigo in (
        "AGENT_UNAVAILABLE",
        "AGENT_TIMEOUT",
        "AGENT_INVALID_RESPONSE",
        "LLM_RATE_LIMITED",
        "LLM_UNAVAILABLE",
        "FRAGMENTS_UNAVAILABLE",
    ):
        patron = rf"""["']?{re.escape(codigo)}["']?\s*:\s*["']([^"']+)["']"""
        coincidencia = re.search(patron, html)
        assert coincidencia is not None, (
            f"Falta texto legible para el error del agente {codigo}"
        )
        texto_legible = coincidencia.group(1).strip()
        assert texto_legible
        assert texto_legible != codigo

    assert "--profile agente" not in html
    assert "docker compose up -d" in html


def test_ui_incluye_boton_acceso_a_plataforma(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /ui incluye arriba a la izquierda el botón de enlace a /plataforma."""
    monkeypatch.setattr(settings, "ui_habilitada", True)

    respuesta = _cliente_sin_lifespan().get("/ui")

    assert respuesta.status_code == 200
    html = respuesta.text
    assert 'id="btn-plataforma"' in html
    assert 'href="/plataforma"' in html
