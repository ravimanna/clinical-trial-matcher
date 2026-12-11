"""The workbench's only way into the system: the matching service's HTTP API (US-5.2a AC11).

`MatchingApi` makes the two calls the patient search needs and turns every failure into a
`MatchingApiError` carrying one plain sentence for the page. `connect()` is the page's single
way to get one, so tests replace it to route the page to an in-process app.
"""

import os
from typing import Any

import httpx
import streamlit as st

from api.matching_api_errors import ApiProblem, ApiTimedOut, ApiUnreachable
from demo_user import DemoUser

API_BASE_URL_ENV = "API_BASE_URL"
API_BASE_URL_DEFAULT = "http://localhost:8000"

PATIENTS_PATH = "/api/v1/patients"
PATIENT_SEARCHES_PATH = "/api/v1/eligibility/patient-searches"

# Mirrors of the API contract; evals/test_matching_api.py fails if either side changes alone.
PATIENTS_PAGE_LIMIT = 100
SEARCH_DEFAULT_MAX_TRIALS = 10
SEARCH_MAX_TRIALS = 50
SEARCH_DEFAULT_RADIUS_MILES = 100.0
SEARCH_MAX_RADIUS_MILES = 500.0
# A search at the cap of 50 trials takes about 7 minutes; the page waits for it rather than
# setting a lower cap of its own (the cap is the API's to set, D-13).
SEARCH_TIMEOUT_SECONDS = 600.0
CONNECT_TIMEOUT_SECONDS = 10.0


class MatchingApi:
    def __init__(self, base_url: str, *, transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(
            base_url=base_url,
            transport=transport,
            timeout=httpx.Timeout(SEARCH_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
        )

    def close(self) -> None:
        self._client.close()

    def list_patient_ids(self) -> list[str]:
        """Every registry patient's ID, in the API's order (newest first), across all pages."""
        ids: list[str] = []
        while True:
            page = self._request(
                "GET", PATIENTS_PATH, params={"limit": PATIENTS_PAGE_LIMIT, "offset": len(ids)}
            )
            items = page["items"]
            ids += [item["patient_id"] for item in items]
            if not items or len(ids) >= page["total"]:
                return ids

    def search_patient_trials(
        self, actor: DemoUser, *, patient_id: str, max_trials: int, radius_miles: float
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            PATIENT_SEARCHES_PATH,
            json={"patient_id": patient_id, "max_trials": max_trials, "radius_miles": radius_miles},
            headers={"X-Actor-ID": actor.actor_id, "X-Actor-Role": actor.role},
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._client.request(method, path, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ApiUnreachable() from exc
        except httpx.TimeoutException as exc:
            raise ApiTimedOut(SEARCH_TIMEOUT_SECONDS) from exc
        except httpx.TransportError as exc:
            raise ApiUnreachable() from exc
        if response.is_error:
            raise _problem(response)
        return response.json()


def _problem(response: httpx.Response) -> ApiProblem:
    """The ProblemDetails fields worth showing; never the body itself."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("title"), str):
        return ApiProblem(
            response.status_code,
            "The matching service returned an unexpected response",
            f"HTTP {response.status_code}.",
            response.headers.get("X-Request-ID"),
        )
    detail, request_id = body.get("detail"), body.get("request_id")
    return ApiProblem(
        response.status_code,
        body["title"],
        detail if isinstance(detail, str) else None,
        request_id if isinstance(request_id, str) else None,
    )


def api_base_url() -> str:
    return os.environ.get(API_BASE_URL_ENV, API_BASE_URL_DEFAULT)


@st.cache_resource
def connect(base_url: str) -> MatchingApi:
    """One shared client (and connection pool) per API address, for every page session."""
    return MatchingApi(base_url)
