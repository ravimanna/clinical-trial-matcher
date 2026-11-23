import json
import logging
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.core.exceptions import DomainError, ExternalIntegrationError, ResourceNotFoundError
from app.core.logging import StructuredJsonFormatter, request_id_ctx
from app.core.middleware import REQUEST_ID_HEADER
from app.main import create_app


@pytest.fixture
def app() -> FastAPI:
    app = create_app()

    @app.get("/_test/not-found")
    async def not_found() -> None:
        raise ResourceNotFoundError("Trial NCT00000000 not found.")

    @app.get("/_test/upstream")
    async def upstream() -> None:
        raise ExternalIntegrationError("Registry API timed out.", error_code="REGISTRY_TIMEOUT")

    @app.get("/_test/domain")
    async def domain() -> None:
        raise DomainError("Patient profile is incomplete.")

    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    # raise_app_exceptions=False: Starlette re-raises after the 500 handler responds.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_health_returns_status_and_request_id(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"
    assert response.headers[REQUEST_ID_HEADER]


async def test_valid_inbound_request_id_is_propagated(client: httpx.AsyncClient) -> None:
    response = await client.get("/health", headers={REQUEST_ID_HEADER: "abc-123"})

    assert response.headers[REQUEST_ID_HEADER] == "abc-123"


async def test_unsafe_inbound_request_id_is_replaced(client: httpx.AsyncClient) -> None:
    response = await client.get("/health", headers={REQUEST_ID_HEADER: "bad id\twith spaces"})

    assert response.headers[REQUEST_ID_HEADER] != "bad id\twith spaces"
    assert len(response.headers[REQUEST_ID_HEADER]) == 32


@pytest.mark.parametrize(
    ("path", "status", "error_code"),
    [
        ("/_test/not-found", 404, "RESOURCE_NOT_FOUND"),
        ("/_test/upstream", 502, "REGISTRY_TIMEOUT"),
        ("/_test/domain", 400, "DOMAIN_ERROR"),
        ("/_test/boom", 500, "INTERNAL_SERVER_ERROR"),
        ("/does-not-exist", 404, "HTTP_404"),
    ],
)
async def test_errors_render_as_problem_details(
    client: httpx.AsyncClient, path: str, status: int, error_code: str
) -> None:
    response = await client.get(path, headers={REQUEST_ID_HEADER: "req-1"})
    body = response.json()

    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers[REQUEST_ID_HEADER] == "req-1"
    assert set(body) == {"type", "title", "status", "error_code", "detail", "request_id"}
    assert body["status"] == status
    assert body["error_code"] == error_code
    assert body["request_id"] == "req-1"


async def test_unhandled_error_does_not_leak_internals(client: httpx.AsyncClient) -> None:
    response = await client.get("/_test/boom")

    assert "secret internal detail" not in response.text


def test_formatter_emits_single_line_json_with_extras() -> None:
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, "hello\nworld", None, None)
    record.nct_id = "NCT01234567"
    record.level = "spoofed"  # extras must not override the envelope
    token = request_id_ctx.set("req-42")
    try:
        line = StructuredJsonFormatter().format(record)
    finally:
        request_id_ctx.reset(token)

    payload = json.loads(line)
    assert "\n" not in line
    assert payload["level"] == "INFO"
    assert payload["request_id"] == "req-42"
    assert payload["message"] == "hello\nworld"
    assert payload["nct_id"] == "NCT01234567"
    assert {"timestamp_utc", "logger"} <= payload.keys()
