"""Unit tests for ui/api/matching_api.py: the workbench's only way into the system (AC8, AC9, AC11).

The API is faked at the transport layer (`httpx.MockTransport`); the contract-mirror tests read
the real app's OpenAPI document, so a limit changed on one side fails here.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from api.matching_api import (
    PATIENTS_PAGE_LIMIT,
    SEARCH_DEFAULT_MAX_TRIALS,
    SEARCH_DEFAULT_RADIUS_MILES,
    SEARCH_MAX_RADIUS_MILES,
    SEARCH_MAX_TRIALS,
    SEARCH_TIMEOUT_SECONDS,
    MatchingApi,
)
from api.matching_api_errors import ApiProblem, ApiTimedOut, ApiUnreachable
from demo_user import DEMO_USERS, DemoUser
from evals.helpers import ApiClientFactory

BASE_URL = "http://matching.test"
COORDINATOR = DEMO_USERS[0]
PROBLEM = {
    "type": "about:blank",
    "title": "Internal Server Error",
    "status": 500,
    "error_code": None,
    "detail": "An unexpected error occurred.",
    "request_id": "req-123",
}


def _api(handler: Callable[[httpx.Request], httpx.Response]) -> MatchingApi:
    return MatchingApi(BASE_URL, transport=httpx.MockTransport(handler))


def _raise(exc: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


def _search(api: MatchingApi, actor: DemoUser = COORDINATOR) -> dict[str, Any]:
    return api.search_patient_trials(
        actor, patient_id="SYNTH-PT-001", max_trials=3, radius_miles=25.0
    )


# --- Demo users (AC2) -----------------------------------------------------------------------


def test_demo_users_are_the_fixed_coordinator_then_physician() -> None:
    assert [(u.actor_id, u.role, u.display_name) for u in DEMO_USERS] == [
        ("demo-coordinator", "COORDINATOR", "Demo Coordinator"),
        ("demo-physician", "PHYSICIAN", "Demo Physician"),
    ]


# --- Requests --------------------------------------------------------------------------------


def test_patient_ids_follow_every_page_in_the_api_order() -> None:
    ids = [f"SYNTH-PT-{n:03d}" for n in range(1, 151)]
    seen: list[httpx.QueryParams] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/patients"
        seen.append(request.url.params)
        limit, offset = int(request.url.params["limit"]), int(request.url.params["offset"])
        page = [{"patient_id": i} for i in ids[offset : offset + limit]]
        return httpx.Response(200, json={"items": page, "total": len(ids)})

    assert _api(handler).list_patient_ids() == ids
    assert [(p["limit"], p["offset"]) for p in seen] == [("100", "0"), ("100", "100")]


def test_patient_ids_stop_when_a_page_comes_back_empty() -> None:
    # A registry that shrinks between pages must not loop forever.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [], "total": 5})

    assert _api(handler).list_patient_ids() == []


def test_search_sends_the_choices_as_the_chosen_demo_user() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"results": []})

    assert _search(_api(handler), DEMO_USERS[1]) == {"results": []}

    (request,) = sent
    assert (request.method, request.url.path) == ("POST", "/api/v1/eligibility/patient-searches")
    assert json.loads(request.content) == {
        "patient_id": "SYNTH-PT-001",
        "max_trials": 3,
        "radius_miles": 25.0,
    }
    assert request.headers["X-Actor-ID"] == "demo-physician"
    assert request.headers["X-Actor-Role"] == "PHYSICIAN"


def test_search_waits_for_the_longest_search_the_api_allows() -> None:
    # AC9: the cap of 50 trials takes about 7 minutes, so the read timeout must exceed it.
    timeouts: list[dict[str, float | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, json={"results": []})

    _search(_api(handler))

    assert SEARCH_TIMEOUT_SECONDS >= 600
    assert timeouts[0]["read"] == SEARCH_TIMEOUT_SECONDS


# --- Failures (AC8) --------------------------------------------------------------------------


def test_problem_details_become_a_plain_message_with_the_request_id() -> None:
    api = _api(lambda request: httpx.Response(500, json=PROBLEM))

    with pytest.raises(ApiProblem) as raised:
        _search(api)

    assert raised.value.user_message == (
        "Internal Server Error: An unexpected error occurred. Request ID: req-123"
    )


def test_a_problem_without_a_request_id_omits_it() -> None:
    body = {k: v for k, v in PROBLEM.items() if k != "request_id"}
    with pytest.raises(ApiProblem) as raised:
        _search(_api(lambda request: httpx.Response(422, json=body)))

    assert "Request ID" not in raised.value.user_message


def test_an_unexpected_error_body_is_never_shown() -> None:
    api = _api(lambda request: httpx.Response(502, text="<html>secret upstream page</html>"))

    with pytest.raises(ApiProblem) as raised:
        _search(api)

    message = raised.value.user_message
    assert "secret" not in message and "<" not in message
    assert "HTTP 502" in message


def test_list_failures_are_reported_the_same_way() -> None:
    with pytest.raises(ApiProblem):
        _api(lambda request: httpx.Response(500, json=PROBLEM)).list_patient_ids()


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ConnectError("refused"),
        httpx.ConnectTimeout("slow connect"),
        httpx.RemoteProtocolError("dropped"),
    ],
)
def test_an_unreachable_api_reads_as_unreachable(exc: Exception) -> None:
    with pytest.raises(ApiUnreachable) as raised:
        _api(_raise(exc)).list_patient_ids()

    assert raised.value.user_message == "The matching service could not be reached."


def test_a_search_that_outlasts_the_timeout_says_so() -> None:
    with pytest.raises(ApiTimedOut) as raised:
        _search(_api(_raise(httpx.ReadTimeout("too slow"))))

    assert "10 minutes" in raised.value.user_message


# --- The page's limits mirror the API contract -------------------------------------------------


async def _openapi(app_client: ApiClientFactory) -> dict[str, Any]:
    async with app_client() as client:
        response = await client.get("/openapi.json")
    assert response.status_code == 200
    return response.json()


def _schema(openapi: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    return openapi["components"]["schemas"][ref.rsplit("/", 1)[-1]] if ref else schema


async def test_search_limits_mirror_the_api(app_client: ApiClientFactory) -> None:
    openapi = await _openapi(app_client)
    body = openapi["paths"]["/api/v1/eligibility/patient-searches"]["post"]["requestBody"]
    fields = _schema(openapi, body["content"]["application/json"]["schema"])["properties"]

    assert fields["max_trials"]["default"] == SEARCH_DEFAULT_MAX_TRIALS
    assert fields["max_trials"]["maximum"] == SEARCH_MAX_TRIALS
    assert fields["radius_miles"]["default"] == SEARCH_DEFAULT_RADIUS_MILES
    assert fields["radius_miles"]["maximum"] == SEARCH_MAX_RADIUS_MILES


async def test_patient_page_limit_mirrors_the_api(app_client: ApiClientFactory) -> None:
    openapi = await _openapi(app_client)
    (limit,) = [
        _schema(openapi, p["schema"])
        for p in openapi["paths"]["/api/v1/patients"]["get"]["parameters"]
        if p["name"] == "limit"
    ]

    assert limit["maximum"] == PATIENTS_PAGE_LIMIT
