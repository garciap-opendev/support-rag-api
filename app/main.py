from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import models  # noqa: F401
from app.database import get_db, init_db


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize database extension and tables on startup."""
    init_db()
    yield


app = FastAPI(title="Support RAG API", lifespan=lifespan)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    """Return service health and database connectivity status."""
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}
