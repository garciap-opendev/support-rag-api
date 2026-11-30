from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import models  # noqa: F401
from app.api.documents import router as documents_router
from app.database import get_db, init_db
from app.errors import (
    ApiError,
    api_error_handler,
    http_exception_handler,
    unhandled_exception_handler,
    validation_exception_handler,
)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize database extension and tables on startup."""
    init_db()
    yield


app = FastAPI(title="Support RAG API", lifespan=lifespan)

# Formato único de error: {"error": "CODIGO", "mensaje": "..."} (ver app/errors.py).
app.add_exception_handler(ApiError, api_error_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)

app.include_router(documents_router)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    """Return service health and database connectivity status."""
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}
