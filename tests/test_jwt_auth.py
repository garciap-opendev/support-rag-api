"""Tests unitarios y HTTP para la validación de Authorization Bearer (HS256) en cliente_actual.py."""

import base64
from datetime import UTC, datetime, timedelta
import json
import logging
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import jwt
import pytest

from app.api.cliente_actual import cliente_id_actual, resolver_cliente_id_desde_token
from app.config import settings
from app.errors import ApiError, ErrorCode
from app.models import Cliente
from app.services.ingestion import IngestionResult


def _b64url(data: dict) -> str:
    crudo = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(crudo).rstrip(b"=").decode("ascii")


def _crear_token(
    payload: dict | None = None,
    *,
    secreto: str | None = None,
    algoritmo: str = "HS256",
    delta_exp: timedelta | None = timedelta(minutes=15),
) -> str:
    """Firma un JWT con PyJWT para los tests."""
    datos = dict(payload) if payload is not None else {"clienteId": "omint"}
    if delta_exp is not None and "exp" not in datos:
        datos["exp"] = int((datetime.now(UTC) + delta_exp).timestamp())
    clave = secreto if secreto is not None else settings.jwt_secret.get_secret_value()
    return jwt.encode(datos, clave, algorithm=algoritmo)


def _token_alg_none(
    cliente_id: str = "omint",
    *,
    alg: str = "none",
    firma: str = "",
) -> str:
    """Construye manualmente un JWT sin firma con header `alg: none` (o variantes)."""
    header = _b64url({"alg": alg, "typ": "JWT"})
    payload = _b64url(
        {
            "clienteId": cliente_id,
            "exp": int((datetime.now(UTC) + timedelta(minutes=15)).timestamp()),
        }
    )
    return f"{header}.{payload}.{firma}"


def _assert_401_http(respuesta, codigo: str) -> dict:
    assert respuesta.status_code == 401
    assert respuesta.headers.get("www-authenticate") == "Bearer"
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == codigo
    assert isinstance(cuerpo["mensaje"], str) and cuerpo["mensaje"]
    return cuerpo


# --- Token válido y cliente activo ------------------------------------------------


def test_token_valido_con_cliente_activo_devuelve_cliente_id(
    db_falsa: MagicMock,
) -> None:
    """Un JWT HS256 válido con cliente activo resuelve el clienteId limpio."""
    token = _crear_token(
        {"sub": "usuario-1", "clienteId": " omint ", "aud": "support-rag-api"}
    )

    cliente_id = cliente_id_actual(authorization=f"Bearer {token}", db=db_falsa)

    assert cliente_id == "omint"
    db_falsa.get.assert_called_once_with(Cliente, "omint")


def test_esquema_bearer_acepta_minusculas(db_falsa: MagicMock) -> None:
    """El esquema Bearer en Authorization es insensible a mayúsculas/minúsculas."""
    token = _crear_token({"clienteId": "omint"})

    cliente_id = resolver_cliente_id_desde_token(db_falsa, f"bearer {token}")

    assert cliente_id == "omint"


def test_http_token_valido_con_cliente_activo_e_ignora_query_cliente_id(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """GET /api/documents toma clienteId del token y no exige coincidencia con query params."""
    db_falsa.execute.return_value.all.return_value = []
    token = _crear_token({"clienteId": "omint"})

    respuesta = client.get(
        "/api/documents",
        params={"clienteId": "otro-cliente"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert respuesta.status_code == 200
    assert respuesta.json() == []
    db_falsa.get.assert_called_once_with(Cliente, "omint")


# --- 401 TOKEN_MISSING ------------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "   ",
        "Bearer",
        "Bearer   ",
        "bearer\t ",
        "Basic dXNlcjpwYXNz",
        "Token abc.def.ghi",
        "sin-esquema",
    ],
)
def test_token_missing_unitario(db_falsa: MagicMock, header: str | None) -> None:
    """Sin header Authorization o formato Bearer ausente/vacío -> 401 TOKEN_MISSING."""
    with pytest.raises(ApiError) as exc_info:
        cliente_id_actual(authorization=header, db=db_falsa)

    err = exc_info.value
    assert err.status_code == 401
    assert err.error is ErrorCode.TOKEN_MISSING
    assert err.headers == {"WWW-Authenticate": "Bearer"}
    db_falsa.get.assert_not_called()


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer   "},
        {"Authorization": "Basic dXNlcjpwYXNz"},
    ],
)
def test_token_missing_http(
    client: TestClient, db_falsa: MagicMock, headers: dict[str, str]
) -> None:
    """HTTP sin token válido en Bearer -> 401 TOKEN_MISSING con {error, mensaje} y WWW-Authenticate."""
    respuesta = client.get("/api/documents", headers=headers)

    _assert_401_http(respuesta, "TOKEN_MISSING")
    db_falsa.get.assert_not_called()


# --- 401 TOKEN_INVALID ------------------------------------------------------------


def test_token_firma_alterada_401_token_invalid(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """Token con la firma manipulada -> 401 TOKEN_INVALID."""
    token = _crear_token({"clienteId": "omint"})
    partes = token.split(".")
    firma_alterada = ("A" if partes[2][0] != "A" else "B") + partes[2][1:]
    token_alterado = f"{partes[0]}.{partes[1]}.{firma_alterada}"

    respuesta = client.get(
        "/api/documents", headers={"Authorization": f"Bearer {token_alterado}"}
    )

    _assert_401_http(respuesta, "TOKEN_INVALID")
    db_falsa.get.assert_not_called()


def test_token_firmado_con_otro_secreto_401_token_invalid(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """Token firmado con una clave distinta de JWT_SECRET -> 401 TOKEN_INVALID."""
    token = _crear_token(
        {"clienteId": "omint"},
        secreto="otro-secreto-completamente-distinto-con-mas-de-32-bytes",
    )

    respuesta = client.get(
        "/api/documents", headers={"Authorization": f"Bearer {token}"}
    )

    _assert_401_http(respuesta, "TOKEN_INVALID")
    db_falsa.get.assert_not_called()


@pytest.mark.parametrize(
    "header",
    [
        "Bearer no-es-un-jwt",
        "Bearer solo.dos",
        "Bearer aaa.bbb.ccc",
        "Bearer uno dos",
    ],
)
def test_token_mal_formado_401_token_invalid(
    client: TestClient, db_falsa: MagicMock, header: str
) -> None:
    """Token mal formado o con partes extra -> 401 TOKEN_INVALID."""
    respuesta = client.get("/api/documents", headers={"Authorization": header})

    _assert_401_http(respuesta, "TOKEN_INVALID")
    db_falsa.get.assert_not_called()


@pytest.mark.parametrize(
    "token",
    [
        _token_alg_none(alg="none", firma=""),
        _token_alg_none(alg="none", firma="firma-falsa"),
        _token_alg_none(alg="None", firma=""),
        _token_alg_none(alg="NONE", firma=""),
        _crear_token(
            {"clienteId": "omint"},
            secreto="secreto-largo-para-hs384-que-supera-los-48-caracteres-minimos",
            algoritmo="HS384",
        ),
        _crear_token(
            {"clienteId": "omint"},
            secreto="secreto-largo-para-hs512-que-supera-los-64-caracteres-minimos-requeridos",
            algoritmo="HS512",
        ),
        f"{_b64url({'alg': 'RS256', 'typ': 'JWT'})}.{_b64url({'clienteId': 'omint', 'exp': 4102444800})}.firma",
    ],
)
def test_algoritmo_none_o_no_permitido_401_token_invalid(
    client: TestClient, db_falsa: MagicMock, token: str
) -> None:
    """Rechaza explícitamente alg: none y cualquier algoritmo distinto de HS256."""
    respuesta = client.get(
        "/api/documents", headers={"Authorization": f"Bearer {token}"}
    )

    _assert_401_http(respuesta, "TOKEN_INVALID")
    db_falsa.get.assert_not_called()


def test_token_sin_exp_401_token_invalid(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """Un JWT sin claim `exp` es rechazado con 401 TOKEN_INVALID."""
    token = _crear_token({"clienteId": "omint"}, delta_exp=None)

    respuesta = client.get(
        "/api/documents", headers={"Authorization": f"Bearer {token}"}
    )

    _assert_401_http(respuesta, "TOKEN_INVALID")
    db_falsa.get.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"sub": "usuario-1"},
        {"clienteId": None},
        {"clienteId": ""},
        {"clienteId": "   "},
        {"clienteId": 123},
        {"clienteId": True},
        {"clienteId": ["omint"]},
    ],
)
def test_payload_sin_cliente_id_valido_401_token_invalid(
    client: TestClient, db_falsa: MagicMock, payload: dict
) -> None:
    """Payload sin `clienteId` o con valor vacío/no string -> 401 TOKEN_INVALID."""
    token = _crear_token(payload)

    respuesta = client.get(
        "/api/documents", headers={"Authorization": f"Bearer {token}"}
    )

    _assert_401_http(respuesta, "TOKEN_INVALID")
    db_falsa.get.assert_not_called()


def test_token_expirado_con_firma_invalida_da_token_invalid_no_expired(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """La firma se valida antes de confiar en `exp`: vencido + mala firma -> TOKEN_INVALID."""
    token = _crear_token(
        {"clienteId": "omint"},
        secreto="otra-clave-secreta-invalida-con-mas-de-32-bytes-para-test",
        delta_exp=timedelta(minutes=-5),
    )

    respuesta = client.get(
        "/api/documents", headers={"Authorization": f"Bearer {token}"}
    )

    _assert_401_http(respuesta, "TOKEN_INVALID")
    db_falsa.get.assert_not_called()


# --- 401 TOKEN_EXPIRED ------------------------------------------------------------


def test_token_expirado_401_token_expired(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """Token con firma HS256 válida pero vencido (`exp` pasado) -> 401 TOKEN_EXPIRED."""
    token = _crear_token({"clienteId": "omint"}, delta_exp=timedelta(seconds=-10))

    respuesta = client.get(
        "/api/documents", headers={"Authorization": f"Bearer {token}"}
    )

    _assert_401_http(respuesta, "TOKEN_EXPIRED")
    db_falsa.get.assert_not_called()


# --- 400 UNKNOWN_CLIENT -----------------------------------------------------------


def test_cliente_inexistente_en_token_400_unknown_client(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """Token válido cuyo clienteId no existe en `clientes` -> 400 UNKNOWN_CLIENT."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = None
    token = _crear_token({"clienteId": "fantasma"})

    respuesta = client.get(
        "/api/documents", headers={"Authorization": f"Bearer {token}"}
    )

    assert respuesta.status_code == 400
    assert "www-authenticate" not in respuesta.headers
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "UNKNOWN_CLIENT"
    assert cuerpo["mensaje"] == "El cliente 'fantasma' no existe o está inactivo."
    db_falsa.get.assert_called_once_with(Cliente, "fantasma")


def test_cliente_inactivo_en_token_400_unknown_client(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """Token válido cuyo cliente existe pero está inactivo -> 400 UNKNOWN_CLIENT."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = Cliente(id="viejo", nombre="Viejo", activo=False)
    token = _crear_token({"clienteId": "viejo"})

    respuesta = client.get(
        "/api/documents", headers={"Authorization": f"Bearer {token}"}
    )

    assert respuesta.status_code == 400
    assert "www-authenticate" not in respuesta.headers
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "UNKNOWN_CLIENT"
    assert cuerpo["mensaje"] == "El cliente 'viejo' no existe o está inactivo."
    db_falsa.get.assert_called_once_with(Cliente, "viejo")


# --- Seguridad: nunca loguear ni exponer token ni JWT_SECRET ----------------------


def test_no_expone_ni_loguea_token_ni_jwt_secret(
    client: TestClient,
    db_falsa: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Ni el token ni JWT_SECRET aparecen en respuestas, headers, excepciones ni logs."""
    secreto = settings.jwt_secret.get_secret_value()
    token_valido = _crear_token({"clienteId": "omint"})
    token_expirado = _crear_token(
        {"clienteId": "omint"}, delta_exp=timedelta(minutes=-1)
    )
    token_invalido = f"{token_valido}x"
    db_falsa.execute.return_value.all.return_value = []

    with caplog.at_level(logging.DEBUG):
        resp_ok = client.get(
            "/api/documents", headers={"Authorization": f"Bearer {token_valido}"}
        )
        resp_exp = client.get(
            "/api/documents", headers={"Authorization": f"Bearer {token_expirado}"}
        )
        resp_inv = client.get(
            "/api/documents", headers={"Authorization": f"Bearer {token_invalido}"}
        )

    assert resp_ok.status_code == 200
    assert resp_exp.status_code == 401
    assert resp_inv.status_code == 401

    for valor_sensible in (secreto, token_valido, token_expirado, token_invalido):
        assert valor_sensible not in caplog.text
        for resp in (resp_ok, resp_exp, resp_inv):
            assert valor_sensible not in resp.text
            assert valor_sensible not in str(dict(resp.headers))


# --- POST /api/documents con Bearer JWT (JWT-3) -----------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer   "},
    ],
)
def test_post_sin_token_401_token_missing(
    client: TestClient, db_falsa: MagicMock, headers: dict[str, str]
) -> None:
    """POST /api/documents sin token Bearer -> 401 TOKEN_MISSING sin consultar DB."""
    respuesta = client.post(
        "/api/documents",
        headers=headers,
        files={"file": ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")},
    )

    _assert_401_http(respuesta, "TOKEN_MISSING")
    db_falsa.get.assert_not_called()


def test_post_token_firma_alterada_401_token_invalid(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """POST /api/documents con firma alterada -> 401 TOKEN_INVALID sin consultar DB."""
    token = _crear_token({"clienteId": "omint"})
    partes = token.split(".")
    firma_alterada = ("A" if partes[2][0] != "A" else "B") + partes[2][1:]
    token_alterado = f"{partes[0]}.{partes[1]}.{firma_alterada}"

    respuesta = client.post(
        "/api/documents",
        headers={"Authorization": f"Bearer {token_alterado}"},
        files={"file": ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")},
    )

    _assert_401_http(respuesta, "TOKEN_INVALID")
    db_falsa.get.assert_not_called()


def test_post_token_expirado_401_token_expired(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """POST /api/documents con token vencido -> 401 TOKEN_EXPIRED sin consultar DB."""
    token = _crear_token({"clienteId": "omint"}, delta_exp=timedelta(seconds=-10))

    respuesta = client.post(
        "/api/documents",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")},
    )

    _assert_401_http(respuesta, "TOKEN_EXPIRED")
    db_falsa.get.assert_not_called()


def test_post_token_cliente_inexistente_400_unknown_client(
    client: TestClient, db_falsa: MagicMock
) -> None:
    """POST /api/documents con token válido pero cliente inexistente -> 400 UNKNOWN_CLIENT."""
    db_falsa.get.side_effect = None
    db_falsa.get.return_value = None
    token = _crear_token({"clienteId": "fantasma"})

    respuesta = client.post(
        "/api/documents",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")},
    )

    assert respuesta.status_code == 400
    assert "www-authenticate" not in respuesta.headers
    cuerpo = respuesta.json()
    assert set(cuerpo) == {"error", "mensaje"}
    assert cuerpo["error"] == "UNKNOWN_CLIENT"
    assert cuerpo["mensaje"] == "El cliente 'fantasma' no existe o está inactivo."
    db_falsa.get.assert_called_once_with(Cliente, "fantasma")


def test_post_ignora_cliente_id_del_form_y_usa_el_del_token(
    client: TestClient,
    auth_headers,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/documents ignora el campo `clienteId` del form y opera con el del token."""
    ingesta = MagicMock(
        return_value=IngestionResult(
            document_id=uuid4(), chunks_count=1, already_indexed=False
        )
    )
    monkeypatch.setattr("app.api.documents.ingest_pdf_document", ingesta)

    respuesta = client.post(
        "/api/documents",
        headers=auth_headers("omint"),
        data={"clienteId": "otro-cliente"},
        files={"file": ("manual.pdf", b"%PDF-1.4 contenido", "application/pdf")},
    )

    assert respuesta.status_code == 201
    db_falsa.get.assert_called_once_with(Cliente, "omint")
    ingesta.assert_called_once()
    assert ingesta.call_args.kwargs["client_id"] == "omint"


def test_post_archivo_13mb_sin_token_da_401_no_413(
    client: TestClient,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un archivo de 13 MB sin token responde 401 TOKEN_MISSING (no 413 FILE_TOO_LARGE)."""
    ingesta = MagicMock()
    monkeypatch.setattr("app.api.documents.ingest_pdf_document", ingesta)
    contenido_13mb = b"%PDF-" + b"0" * (13 * 1024 * 1024 - len(b"%PDF-"))

    respuesta = client.post(
        "/api/documents",
        files={"file": ("grande.pdf", contenido_13mb, "application/pdf")},
    )

    _assert_401_http(respuesta, "TOKEN_MISSING")
    db_falsa.get.assert_not_called()
    ingesta.assert_not_called()


def test_post_txt_sin_token_da_401_no_unsupported_file_type(
    client: TestClient,
    db_falsa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un archivo .txt sin token responde 401 TOKEN_MISSING (no UNSUPPORTED_FILE_TYPE)."""
    ingesta = MagicMock()
    monkeypatch.setattr("app.api.documents.ingest_pdf_document", ingesta)

    respuesta = client.post(
        "/api/documents",
        files={"file": ("notas.txt", b"texto plano", "text/plain")},
    )

    _assert_401_http(respuesta, "TOKEN_MISSING")
    db_falsa.get.assert_not_called()
    ingesta.assert_not_called()
