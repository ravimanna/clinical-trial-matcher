"""Global mapping of domain, framework, and unhandled exceptions to RFC 7807 ProblemDetails."""

import logging
from collections.abc import Awaitable, Callable, Mapping
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.exceptions import (
    AppError,
    DomainError,
    ExternalIntegrationError,
    PermissionDeniedError,
    ResourceNotFoundError,
)
from app.core.logging import request_id_ctx
from app.core.middleware import REQUEST_ID_HEADER
from app.schemas.problem_details import PROBLEM_JSON_MEDIA_TYPE, ProblemDetails

logger = logging.getLogger("app.http")


def _problem_response(
    request: Request,
    *,
    status_code: int,
    error_code: str,
    detail: str,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    # The 500 handler runs outside RequestContextMiddleware (after the ContextVar is reset),
    # so request.state is the primary source and the ContextVar only a fallback.
    request_id = getattr(request.state, "request_id", None) or request_id_ctx.get()
    problem = ProblemDetails(
        title=HTTPStatus(status_code).phrase,
        status=status_code,
        error_code=error_code,
        detail=detail,
        request_id=request_id,
    )
    return JSONResponse(
        content=problem.model_dump(),
        status_code=status_code,
        media_type=PROBLEM_JSON_MEDIA_TYPE,
        headers={**(headers or {}), REQUEST_ID_HEADER: request_id},
    )


# One row per AppError subclass. Starlette resolves handlers by MRO, so the more specific
# ResourceNotFoundError keeps its own 404 even though it subclasses DomainError.
_APP_ERROR_RESPONSES: tuple[tuple[type[AppError], int, int, str], ...] = (
    (ResourceNotFoundError, 404, logging.INFO, "request.not_found"),
    (PermissionDeniedError, 403, logging.WARNING, "request.refused"),
    (ExternalIntegrationError, 502, logging.ERROR, "request.upstream_failed"),
    (DomainError, 400, logging.WARNING, "request.rejected"),
)


def _app_error_handler(
    status_code: int, log_level: int, event: str
) -> Callable[[Request, Exception], Awaitable[JSONResponse]]:
    async def handle(request: Request, exc: Exception) -> JSONResponse:
        if not isinstance(exc, AppError):  # pragma: no cover - registration guarantees this
            raise exc
        logger.log(log_level, event, extra={"app_error_code": exc.error_code})
        return _problem_response(
            request, status_code=status_code, error_code=exc.error_code, detail=exc.message
        )

    return handle


def register_exception_handlers(app: FastAPI) -> None:
    for exc_type, status_code, log_level, event in _APP_ERROR_RESPONSES:
        app.add_exception_handler(exc_type, _app_error_handler(status_code, log_level, event))

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Report field locations and messages only; never echo submitted input values (PHI risk).
        detail = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        return _problem_response(
            request, status_code=422, error_code="REQUEST_VALIDATION_ERROR", detail=detail
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _problem_response(
            request,
            status_code=exc.status_code,
            error_code=f"HTTP_{exc.status_code}",
            detail=str(exc.detail),
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def handle_unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        # Traceback is already logged by RequestContextMiddleware; never leak internals here.
        return _problem_response(
            request,
            status_code=500,
            error_code="INTERNAL_SERVER_ERROR",
            detail="An unexpected error occurred.",
        )
