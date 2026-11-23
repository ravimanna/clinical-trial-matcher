"""Composition root: wires configuration, logging, middleware, error handlers, and routers."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app.core.config import get_settings
from app.core.database import engine
from app.core.error_handlers import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.routers import audit_logs, facilities, health, patients, studies

logger = logging.getLogger(__name__)

# Applied once here; routers declare resource-relative prefixes only.
API_V1_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logger.info("app.startup", extra={"app_name": settings.APP_NAME, "env": settings.ENVIRONMENT})
    # One pooled client for all outbound calls; closed (with its connections) on shutdown.
    async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as http_client:
        app.state.http_client = http_client
        yield
    await engine.dispose()
    logger.info("app.shutdown")


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(debug=settings.DEBUG)

    # `debug` is intentionally not forwarded to FastAPI: Starlette's debug mode replaces the
    # 500 handler with an HTML traceback page, which would break the ProblemDetails contract.
    app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    app.include_router(health.router)
    for versioned in (studies.router, facilities.router, patients.router, audit_logs.router):
        app.include_router(versioned, prefix=API_V1_PREFIX)

    return app


app = create_app()
