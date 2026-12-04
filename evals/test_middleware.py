"""X-Request-ID propagation (app/core/middleware.py)."""

from collections.abc import AsyncIterator

import httpx
import pytest

from app.core.middleware import REQUEST_ID_HEADER
from evals.helpers import ApiClientFactory


@pytest.fixture
async def client(app_client: ApiClientFactory) -> AsyncIterator[httpx.AsyncClient]:
    async with app_client() as client:
        yield client


async def test_valid_inbound_request_id_is_propagated(client: httpx.AsyncClient) -> None:
    response = await client.get("/health", headers={REQUEST_ID_HEADER: "abc-123"})

    assert response.headers[REQUEST_ID_HEADER] == "abc-123"


async def test_unsafe_inbound_request_id_is_replaced(client: httpx.AsyncClient) -> None:
    response = await client.get("/health", headers={REQUEST_ID_HEADER: "bad id\twith spaces"})

    assert response.headers[REQUEST_ID_HEADER] != "bad id\twith spaces"
    assert len(response.headers[REQUEST_ID_HEADER]) == 32
