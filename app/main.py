from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import APP_NAME
from app.database import Base, engine
from app import models  # noqa: F401 - registers model metadata
from app.routers import health, pages


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Convenient for the first local prototype.
    # Production schema changes will use Alembic migrations.
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title=APP_NAME, version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/static"), name="static")
app.include_router(pages.router)
app.include_router(health.router, prefix="/api/v1")
