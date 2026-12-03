from __future__ import annotations

import hmac
import logging
import re
import threading
import time
import uuid
from collections import defaultdict, deque

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes import router
from app.config import load_settings
from app.services.container import AppServices

logger = logging.getLogger(__name__)
settings = load_settings()
app = FastAPI(
    title=settings.app_name.upper(),
    version="0.1.0",
    description="Autonomous Software Engineer Platform API.",
)
app.state.services = AppServices.create(settings)
app.state.request_buckets = defaultdict(deque)
app.state.request_buckets_lock = threading.Lock()
app.include_router(router)


@app.middleware("http")
async def protect_api(request: Request, call_next):
    request_id = request.headers.get("x-request-id", "")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", request_id):
        request_id = uuid.uuid4().hex
    request.state.request_id = request_id

    if settings.api_token and request.url.path not in {"/health", "/ready", "/"}:
        authorization = request.headers.get("authorization", "")
        scheme, _, supplied_token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            supplied_token, settings.api_token
        ):
            response = JSONResponse(
                status_code=401,
                content={"detail": "A valid bearer token is required."},
                headers={"WWW-Authenticate": "Bearer"},
            )
            response.headers["X-Request-ID"] = request_id
            return response

    if request.url.path.startswith("/api/v1/"):
        client_host = request.client.host if request.client else "unknown"
        now = time.monotonic()
        window_start = now - 60
        with app.state.request_buckets_lock:
            if client_host not in app.state.request_buckets and len(app.state.request_buckets) >= 10000:
                stale_hosts = [
                    host
                    for host, bucket in app.state.request_buckets.items()
                    if not bucket or bucket[-1] <= window_start
                ]
                for host in stale_hosts:
                    del app.state.request_buckets[host]
                if len(app.state.request_buckets) >= 10000:
                    client_host = "__rate_limit_overflow__"
            bucket = app.state.request_buckets[client_host]
            while bucket and bucket[0] <= window_start:
                bucket.popleft()
            if len(bucket) >= settings.api_rate_limit_per_minute:
                response = JSONResponse(
                    status_code=429,
                    content={"detail": "API request rate limit exceeded."},
                    headers={"Retry-After": "60"},
                )
                response.headers["X-Request-ID"] = request_id
                return response
            bucket.append(now)

    started = time.monotonic()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "request_complete",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": round((time.monotonic() - started) * 1000),
        },
    )
    return response


@app.get("/")
async def root() -> dict[str, str]:
    return {"service": settings.app_name, "status": "running"}


@app.get("/ready")
def readiness() -> JSONResponse:
    try:
        with app.state.services.database.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("readiness_check_failed")
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "unavailable"},
        )
    return JSONResponse(content={"status": "ready", "database": "available"})
