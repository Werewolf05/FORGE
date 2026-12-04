from __future__ import annotations

import hmac
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.api.routes import router
from app.config import load_settings
from app.observability import configure_telemetry
from app.services.container import AppServices

settings = load_settings()
logger = logging.getLogger("asep.http")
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
app.state.settings = settings


@app.middleware("http")
async def request_context(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    request_id = request.headers.get("X-Request-ID")
    if not request_id or len(request_id) > 128 or any(ord(char) < 33 for char in request_id):
        request_id = uuid.uuid4().hex
    request.state.request_id = request_id
    request.state.user_id = "local"
    response: Response | None = None
    if request.url.path.startswith("/api/v1/") and settings.environment == "production":
        authorization = request.headers.get("Authorization", "")
        supplied = authorization[7:] if authorization.startswith("Bearer ") else ""
        authenticated_user = None
        for user_id, expected_token in settings.auth_tokens.items():
            if hmac.compare_digest(supplied, expected_token):
                authenticated_user = user_id
        if authenticated_user is None:
            response = JSONResponse(
                status_code=401,
                content={"detail": "A valid bearer token is required."},
                headers={"X-Request-ID": request_id},
            )
            logger.info(
                "http_request",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": 401,
                    "duration_ms": 0,
                },
            )
            return response
        request.state.user_id = authenticated_user

    task_match = re.match(r"^/api/v1/tasks/(task-[0-9a-f]{32})(?:/|$)", request.url.path)
    if task_match is not None:
        try:
            task = app.state.services.task_service.get_task(task_match.group(1))
        except KeyError:
            task = None
        if task is None or task.owner_id != request.state.user_id:
            return JSONResponse(
                status_code=404,
                content={"detail": "Task was not found."},
                headers={"X-Request-ID": request_id},
            )
    started = time.perf_counter()
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        logger.info(
            "http_request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code if response is not None else 500,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )


app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["Content-Type", "Authorization", "X-Request-ID"],
)
app.include_router(router)


@app.get("/")
async def root() -> dict[str, str]:
    return {"service": settings.app_name, "status": "running"}
