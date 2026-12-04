"""Liveness endpoint (app/routers/health.py)."""

from collections.abc import AsyncIterator

import httpx
import pytest

from app.core.middleware import REQUEST_ID_HEADER
from evals.helpers import ApiClientFactory


@pytest.fixture
async def client(app_client: ApiClientFactory) -> AsyncIterator[httpx.AsyncClient]:
    async with app_client() as client:
        yield client


async def test_health_returns_status_and_request_id(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"
    assert response.headers[REQUEST_ID_HEADER]
