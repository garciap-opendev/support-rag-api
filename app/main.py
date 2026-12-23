import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import models  # noqa: F401
from app.api.chat import router as chat_router
from app.api.consulta import router as consulta_router
from app.api.documentos_cliente import router as documentos_cliente_router
from app.api.documents import router as documents_router
from app.api.login import router as login_router
from app.api.repos import router as repos_router
from app.api.respuesta import router as respuesta_router
from app.config import settings
from app.database import SessionLocal, get_db, init_db
from app.services.embeddings import precargar_modelo
from app.services.repositorios import advertir_clientes_desconocidos
from app.services.sync_programado import SyncProgramado, contar_repos_activos
from app.errors import (
    ApiError,
    api_error_handler,
    http_exception_handler,
    unhandled_exception_handler,
    validation_exception_handler,
)
from app.metricas_db import MiddlewareMetricasDB

# Habilita logs INFO de `app.*` bajo uvicorn/Docker sin pisar handlers existentes (ej. pytest).
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# Evita que clientes HTTP registren URLs internas (como AGENTE_URL) en nivel INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize database extension and tables on startup."""
    init_db()
    if settings.repos_por_cliente:
        db = SessionLocal()
        try:
            advertir_clientes_desconocidos(db)
        finally:
            db.close()

    if not settings.precargar_modelo:
        logger.info(
            "No se precarga el modelo de embeddings porque PRECARGAR_MODELO=false."
        )
    else:
        try:
            segundos = await asyncio.to_thread(precargar_modelo)
        except Exception as exc:
            logger.error(
                "No se pudo precargar el modelo de embeddings (%s): %s. "
                "La API arranca igual y reintentará al primer pedido.",
                settings.embedding_model,
                exc,
            )
        else:
            if segundos is None:
                logger.info(
                    "No se precarga el modelo de embeddings porque EMBEDDING_PROVIDER=%s.",
                    settings.embedding_provider,
                )
            else:
                logger.info(
                    "Modelo de embeddings precargado (%s) en %.1f s",
                    settings.embedding_model,
                    segundos,
                )

    sync_programado: SyncProgramado | None = None
    if settings.sync_intervalo_minutos == 0:
        logger.info("Sync programado apagado (SYNC_INTERVALO_MINUTOS=0)")
    elif contar_repos_activos() == 0:
        logger.info("Sync programado: no hay repos configurados; no se inicia.")
    else:
        sync_programado = SyncProgramado(
            intervalo_segundos=settings.sync_intervalo_minutos * 60,
            al_arrancar=settings.sync_al_arrancar,
        )
        sync_programado.iniciar()
    _app.state.sync_programado = sync_programado

    try:
        yield
    finally:
        if sync_programado is not None:
            await asyncio.to_thread(sync_programado.detener)


app = FastAPI(title="Support RAG API", lifespan=lifespan)

# Formato único de error: {"error": "CODIGO", "mensaje": "..."} (ver app/errors.py).
app.add_exception_handler(ApiError, api_error_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)

# Una línea `Metricas DB ...` por request; se apaga con METRICAS_DB=false.
app.add_middleware(MiddlewareMetricasDB, habilitado=lambda: settings.metricas_db)

app.include_router(login_router)
app.include_router(documents_router)
app.include_router(documentos_cliente_router)
app.include_router(consulta_router)
app.include_router(repos_router)
app.include_router(respuesta_router)
app.include_router(chat_router)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    """Return service health and database connectivity status."""
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}


_UI_INDEX_PATH = Path(__file__).parent / "static" / "ui" / "index.html"
_PLATAFORMA_INDEX_PATH = Path(__file__).parent / "static" / "plataforma" / "index.html"


@app.get("/ui", include_in_schema=False)
def ui_consulta() -> FileResponse:
    """Sirve la página HTML de prueba para consultar la API cuando UI_HABILITADA=true."""
    if not settings.ui_habilitada:
        raise StarletteHTTPException(status_code=404)
    return FileResponse(_UI_INDEX_PATH, media_type="text/html; charset=utf-8")


@app.get("/plataforma", include_in_schema=False)
def plataforma_chat() -> FileResponse:
    """Sirve la pantalla HTML de login y chat cuando PLATAFORMA_HABILITADA=true."""
    if not settings.plataforma_habilitada:
        raise StarletteHTTPException(status_code=404)
    return FileResponse(_PLATAFORMA_INDEX_PATH, media_type="text/html; charset=utf-8")
