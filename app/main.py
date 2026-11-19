from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import router
from app.config import load_settings
from app.observability import configure_telemetry
from app.services.container import AppServices

settings = load_settings()
configure_telemetry(
    settings.telemetry_enabled,
    settings.app_name,
    settings.telemetry_endpoint,
)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    yield
    application.state.services.database.close()


app = FastAPI(
    title=settings.app_name.upper(),
    version="0.1.0",
    description="Autonomous Software Engineer Platform foundation for issue intake, repository inspection, and implementation planning.",
    lifespan=lifespan,
)
app.state.services = AppServices.create(settings)
app.include_router(router)


@app.get("/")
async def root() -> dict[str, str]:
    return {"service": settings.app_name, "status": "running"}
