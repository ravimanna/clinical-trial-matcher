"""Composition root: wires configuration, logging, middleware, error handlers, and routers."""

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from app.core.config import get_settings
from app.core.database import engine
from app.core.error_handlers import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.upstream_clients import open_upstream_clients
from app.routers import (
    audit_logs,
    eligibility,
    facilities,
    health,
    patients,
    reference_data,
    studies,
)

logger = logging.getLogger(__name__)

# Applied once here; routers declare resource-relative prefixes only.
API_V1_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logger.info(
        "app.started",
        extra={"app_name": settings.APP_NAME, "app_environment": settings.ENVIRONMENT},
    )
    async with AsyncExitStack() as stack:
        clients = await open_upstream_clients(settings, stack)
        app.state.http_client = clients.http
        app.state.openai_client = clients.openai
        yield
    await engine.dispose()
    logger.info("app.stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    # Exception messages can carry clinical values, so only a developer's own machine logs them.
    configure_logging(
        debug=settings.DEBUG, include_exception_messages=settings.ENVIRONMENT == "local"
    )

    # `debug` is intentionally not forwarded to FastAPI: Starlette's debug mode replaces the
    # 500 handler with an HTML traceback page, which would break the ProblemDetails contract.
    app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    app.include_router(health.router)
    for versioned in (
        studies.router,
        facilities.router,
        patients.router,
        eligibility.router,
        audit_logs.router,
        reference_data.router,
    ):
        app.include_router(versioned, prefix=API_V1_PREFIX)

    return app


app = create_app()
