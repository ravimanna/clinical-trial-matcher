"""Assertion and query helpers shared across evals."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.synthetic_patient import SyntheticPatientSeedRequest

# Signature of the `api_client` fixture in conftest.py.
ApiClientFactory = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]

# The 10 pinned reference patients (SYNTH-PT-001..010) that the HTTP and service tests seed.
CORE_SCENARIOS_FIXTURE = (
    Path(__file__).resolve().parents[1] / "app" / "data" / "synthetic_core_scenarios.json"
)

PROBLEM_DETAILS_KEYS = frozenset({"type", "title", "status", "error_code", "detail", "request_id"})


async def count_rows(session: AsyncSession, model: type[Any]) -> int:
    return await session.scalar(select(func.count()).select_from(model)) or 0


def assert_problem(response: httpx.Response, status: int, error_code: str) -> dict[str, Any]:
    """Assert an RFC 7807 ProblemDetails response and return its body for further checks."""
    body = response.json()
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert set(body) == PROBLEM_DETAILS_KEYS
    assert (body["status"], body["error_code"]) == (status, error_code)
    assert body["request_id"]
    return body


def load_core_scenarios() -> SyntheticPatientSeedRequest:
    """The 10 pinned reference patients, parsed fresh on every call."""
    return SyntheticPatientSeedRequest.model_validate_json(CORE_SCENARIOS_FIXTURE.read_bytes())
