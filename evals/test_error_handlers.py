"""RFC 7807 ProblemDetails mapping (app/core/error_handlers.py)."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import get_settings
from app.core.exceptions import (
    DomainError,
    ExternalIntegrationError,
    PermissionDeniedError,
    ResourceNotFoundError,
)
from app.core.middleware import REQUEST_ID_HEADER
from evals.helpers import ApiClientFactory, assert_problem


def _add_failure_routes(app: FastAPI) -> None:
    @app.get("/_test/not-found")
    async def not_found() -> None:
        raise ResourceNotFoundError("Trial NCT00000000 not found.")

    @app.get("/_test/upstream")
    async def upstream() -> None:
        raise ExternalIntegrationError("Registry API timed out.", error_code="REGISTRY_TIMEOUT")

    @app.get("/_test/domain")
    async def domain() -> None:
        raise DomainError("Patient profile is incomplete.")

    @app.get("/_test/forbidden")
    async def forbidden() -> None:
        raise PermissionDeniedError("Only clinicians may review.", "REVIEWER_ROLE_NOT_PERMITTED")

    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")


@pytest.fixture
async def client(app_client: ApiClientFactory) -> AsyncIterator[httpx.AsyncClient]:
    async with app_client(setup=_add_failure_routes) as client:
        yield client


@pytest.mark.parametrize(
    ("path", "status", "error_code"),
    [
        ("/_test/not-found", 404, "RESOURCE_NOT_FOUND"),
        ("/_test/upstream", 502, "REGISTRY_TIMEOUT"),
        ("/_test/domain", 400, "DOMAIN_ERROR"),
        ("/_test/forbidden", 403, "REVIEWER_ROLE_NOT_PERMITTED"),
        ("/_test/boom", 500, "INTERNAL_SERVER_ERROR"),
        ("/does-not-exist", 404, "HTTP_404"),
    ],
)
async def test_errors_render_as_problem_details(
    client: httpx.AsyncClient, path: str, status: int, error_code: str
) -> None:
    response = await client.get(path, headers={REQUEST_ID_HEADER: "req-1"})

    body = assert_problem(response, status, error_code)
    assert body["request_id"] == response.headers[REQUEST_ID_HEADER] == "req-1"


async def test_unhandled_error_does_not_leak_internals(client: httpx.AsyncClient) -> None:
    response = await client.get("/_test/boom")

    assert "secret internal detail" not in response.text


@pytest.fixture
def debug_enabled(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DEBUG", "true")
    get_settings.cache_clear()
    yield
    # Runs before monkeypatch restores DEBUG, so the next get_settings() re-reads it.
    get_settings.cache_clear()


async def test_debug_mode_still_hides_internals(
    debug_enabled: None, app_client: ApiClientFactory
) -> None:
    # Starlette's debug mode would replace the 500 handler with an HTML traceback page.
    assert get_settings().DEBUG is True
    async with app_client(setup=_add_failure_routes) as client:
        response = await client.get("/_test/boom")

    assert_problem(response, 500, "INTERNAL_SERVER_ERROR")
    assert "secret internal detail" not in response.text
    assert "Traceback" not in response.text
