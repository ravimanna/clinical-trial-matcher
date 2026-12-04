"""Offline tests for the ClinicalTrials.gov v2 client (US-1.1).

Every request goes through `httpx.MockTransport` (no network), and retry backoff goes through
a recording `sleep_fn` spy, so the retry tests run instantly and assert the exact delays.
Payloads are synthetic: fake NCT ID, contact names, and `example.org` emails.
"""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.clients import ClinicalTrialsClient, normalize_age_years, normalize_sex
from app.core.exceptions import ExternalIntegrationError
from app.core.middleware import REQUEST_ID_HEADER
from app.main import create_app
from app.schemas.ingestion import NormalizedFacilityLocation, NormalizedStudy
from evals.ctgov_fakes import TEST_BASE_URL, ScriptedTransport, SleepSpy, Step


def _location(facility: str, **fields: Any) -> dict[str, Any]:
    return {"facility": facility, **fields}


def _study_payload(**overrides: Any) -> dict[str, Any]:
    protocol: dict[str, Any] = {
        "identificationModule": {
            "nctId": "NCT09990001",
            "briefTitle": "Synthetic Study of Drug X in HER2+ Breast Cancer",
            "officialTitle": "A Phase 2/3 Randomized Synthetic Study of Drug X",
        },
        "statusModule": {"overallStatus": "RECRUITING", "statusVerifiedDate": "2026-10"},
        "designModule": {"studyType": "INTERVENTIONAL", "phases": ["PHASE2", "PHASE3"]},
        "conditionsModule": {"conditions": ["Breast Cancer", "HER2-positive Breast Cancer"]},
        "armsInterventionsModule": {
            "interventions": [
                {"type": "DRUG", "name": "Drug X", "description": "Oral, daily."},
                {"type": "OTHER", "name": "Placebo", "armGroupLabels": ["Control"]},
            ]
        },
        "eligibilityModule": {
            "eligibilityCriteria": (
                "Inclusion Criteria:\n* ECOG 0-1\n\nExclusion Criteria:\n* CNS mets"
            ),
            "healthyVolunteers": False,
            "sex": "FEMALE",
            "minimumAge": "18 Years",
            "maximumAge": "75 Years",
            "stdAges": ["ADULT", "OLDER_ADULT"],
        },
        "contactsLocationsModule": {
            "locations": [
                _location(
                    "Synthetic General Hospital",
                    status="RECRUITING",
                    city="Boston",
                    state="Massachusetts",
                    zip="02114",
                    country="United States",
                    contacts=[
                        {"role": "CONTACT", "phone": "000-000-0000"},
                        {"name": "Alex Example", "role": "CONTACT", "email": "alex@example.org"},
                    ],
                    geoPoint={"lat": 42.3601, "lon": -71.0589},
                ),
                _location("Synthetic Cancer Center", status="NOT_YET_RECRUITING", city="Austin"),
                _location("   ", city="Nowhere"),
            ]
        },
    }
    protocol.update(overrides)
    return {"protocolSection": protocol, "hasResults": False}


def _studies_response(*studies: dict[str, Any], status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code, json={"studies": list(studies), "nextPageToken": "tok"})


@pytest.fixture
def sleep_spy() -> SleepSpy:
    return SleepSpy()


async def _fetch(
    transport: ScriptedTransport, sleep_spy: SleepSpy, **kwargs: Any
) -> list[NormalizedStudy]:
    async with httpx.AsyncClient(transport=transport.as_mock()) as http:
        client = ClinicalTrialsClient(http, base_url=TEST_BASE_URL, sleep_fn=sleep_spy)
        return await client.fetch_studies(**kwargs)


# --- Parsing & normalization ------------------------------------------------------------------


async def test_parses_and_normalizes_realistic_study(sleep_spy: SleepSpy) -> None:
    transport = ScriptedTransport(_studies_response(_study_payload()))

    [study] = await _fetch(transport, sleep_spy)

    assert study.nct_id == "NCT09990001"
    assert study.brief_title == "Synthetic Study of Drug X in HER2+ Breast Cancer"
    assert study.official_title == "A Phase 2/3 Randomized Synthetic Study of Drug X"
    assert study.overall_status == "RECRUITING"
    assert study.phase == "PHASE2/PHASE3"
    assert study.conditions == ["Breast Cancer", "HER2-positive Breast Cancer"]
    assert study.interventions == [
        {"type": "DRUG", "name": "Drug X", "description": "Oral, daily."},
        {"type": "OTHER", "name": "Placebo", "description": None},
    ]
    assert study.eligibility_criteria_raw is not None
    assert study.eligibility_criteria_raw.startswith("Inclusion Criteria:")
    assert (study.sex, study.min_age_years, study.max_age_years) == ("FEMALE", 18, 75)
    assert study.healthy_volunteers is False
    # The blank-named location is dropped: it cannot become a canonical Facility.
    assert study.locations == [
        NormalizedFacilityLocation(
            facility_name="Synthetic General Hospital",
            city="Boston",
            state="Massachusetts",
            zip_code="02114",
            country="United States",
            latitude=42.3601,
            longitude=-71.0589,
            recruitment_status="RECRUITING",
            local_contact_name="Alex Example",
            local_contact_email="alex@example.org",
        ),
        NormalizedFacilityLocation(
            facility_name="Synthetic Cancer Center",
            city="Austin",
            recruitment_status="NOT_YET_RECRUITING",
        ),
    ]
    assert sleep_spy.delays == []


async def test_minimal_study_with_missing_optional_modules_uses_safe_defaults(
    sleep_spy: SleepSpy,
) -> None:
    minimal = {
        "protocolSection": {
            "identificationModule": {"nctId": "NCT09990002", "briefTitle": "Minimal"},
            "statusModule": {"overallStatus": "RECRUITING"},
        }
    }
    transport = ScriptedTransport(_studies_response(minimal))

    [study] = await _fetch(transport, sleep_spy)

    assert study.official_title is None
    assert study.phase is None
    assert study.conditions == [] and study.interventions == [] and study.locations == []
    assert study.eligibility_criteria_raw is None
    assert (study.sex, study.min_age_years, study.max_age_years) == ("ALL", None, None)
    assert study.healthy_volunteers is False


async def test_default_query_params_map_to_ctgov_v2(sleep_spy: SleepSpy) -> None:
    transport = ScriptedTransport(_studies_response())

    assert await _fetch(transport, sleep_spy) == []

    [request] = transport.requests
    assert str(request.url).startswith(f"{TEST_BASE_URL}/studies?")
    assert dict(request.url.params) == {
        "format": "json",
        "pageSize": "20",
        "filter.overallStatus": "RECRUITING",
    }


async def test_explicit_filters_map_to_ctgov_v2_query_params(sleep_spy: SleepSpy) -> None:
    transport = ScriptedTransport(_studies_response())

    await _fetch(
        transport,
        sleep_spy,
        condition="breast cancer",
        intervention="trastuzumab",
        overall_status=["RECRUITING", "NOT_YET_RECRUITING"],
        page_size=50,
    )

    params = dict(transport.requests[0].url.params)
    assert params == {
        "format": "json",
        "pageSize": "50",
        "filter.overallStatus": "RECRUITING,NOT_YET_RECRUITING",
        "query.cond": "breast cancer",
        "query.intr": "trastuzumab",
    }


@pytest.mark.parametrize("page_size", [0, 51])
async def test_out_of_bounds_page_size_is_rejected_before_any_request(
    sleep_spy: SleepSpy, page_size: int
) -> None:
    transport = ScriptedTransport(_studies_response())

    with pytest.raises(ValueError, match="page_size"):
        await _fetch(transport, sleep_spy, page_size=page_size)

    assert transport.requests == []


@pytest.mark.parametrize(
    ("raw_age", "expected"),
    [
        ("18 Years", 18),
        ("1 Year", 1),
        (" 65 years ", 65),
        ("18 Months", 1),
        ("6 Months", 0),
        ("2 Weeks", 0),
        ("10 Days", 0),
        ("12 Hours", 0),
        ("N/A", None),
        (None, None),
        ("", None),
        ("abc", None),
    ],
)
def test_normalize_age_years(raw_age: str | None, expected: int | None) -> None:
    assert normalize_age_years(raw_age) == expected


@pytest.mark.parametrize(
    ("raw_sex", "expected"),
    [
        ("FEMALE", "FEMALE"),
        ("MALE", "MALE"),
        ("ALL", "ALL"),
        ("female", "FEMALE"),
        (" male ", "MALE"),
        (None, "ALL"),
        ("", "ALL"),
    ],
)
def test_normalize_sex(raw_sex: str | None, expected: str) -> None:
    assert normalize_sex(raw_sex) == expected


# --- Retry & error mapping --------------------------------------------------------------------


async def test_recovers_from_429_then_503(sleep_spy: SleepSpy) -> None:
    transport = ScriptedTransport(
        httpx.Response(429), httpx.Response(503), _studies_response(_study_payload())
    )

    studies = await _fetch(transport, sleep_spy)

    assert [s.nct_id for s in studies] == ["NCT09990001"]
    assert len(transport.requests) == 3
    assert sleep_spy.delays == [1.0, 2.0]


async def test_recovers_from_timeout_then_transport_error(sleep_spy: SleepSpy) -> None:
    transport = ScriptedTransport(
        httpx.ReadTimeout("read timed out"),
        httpx.ConnectError("connection refused"),
        _studies_response(_study_payload()),
    )

    studies = await _fetch(transport, sleep_spy)

    assert len(studies) == 1
    assert len(transport.requests) == 3
    assert sleep_spy.delays == [1.0, 2.0]


@pytest.mark.parametrize(
    ("step", "failure"),
    [
        (httpx.Response(503), "HTTP 503"),
        (httpx.Response(429), "HTTP 429"),
        (httpx.ReadTimeout("read timed out"), "timeout"),
    ],
)
async def test_exhausted_retries_raise_external_integration_error(
    sleep_spy: SleepSpy, step: Step, failure: str
) -> None:
    transport = ScriptedTransport(step, repeat_last=True)

    with pytest.raises(ExternalIntegrationError) as excinfo:
        await _fetch(transport, sleep_spy)

    assert excinfo.value.error_code == "CTGOV_UNAVAILABLE"
    assert (
        excinfo.value.message == f"ClinicalTrials.gov v2 unavailable after 4 attempts ({failure})."
    )
    assert len(transport.requests) == 4  # 1 attempt + 3 retries
    assert sleep_spy.delays == [1.0, 2.0, 4.0]


@pytest.mark.parametrize("status_code", [400, 404, 500])
async def test_non_retryable_status_fails_fast(sleep_spy: SleepSpy, status_code: int) -> None:
    upstream_body = "internal upstream detail"
    transport = ScriptedTransport(httpx.Response(status_code, text=upstream_body))

    with pytest.raises(ExternalIntegrationError) as excinfo:
        await _fetch(transport, sleep_spy)

    assert excinfo.value.error_code == "CTGOV_REQUEST_REJECTED"
    assert excinfo.value.message.startswith("ClinicalTrials.gov v2")
    assert upstream_body not in excinfo.value.message  # upstream bodies never reach clients
    assert len(transport.requests) == 1
    assert sleep_spy.delays == []


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not json</html>"),
        _studies_response({"protocolSection": {"identificationModule": {"briefTitle": "No ID"}}}),
    ],
)
async def test_malformed_payload_raises_invalid_response(
    sleep_spy: SleepSpy, response: httpx.Response
) -> None:
    transport = ScriptedTransport(response)

    with pytest.raises(ExternalIntegrationError) as excinfo:
        await _fetch(transport, sleep_spy)

    assert excinfo.value.error_code == "CTGOV_INVALID_RESPONSE"
    assert excinfo.value.message.startswith("ClinicalTrials.gov v2")


# --- RFC 7807 mapping through the real app --------------------------------------------------


@pytest.fixture
async def ctgov_outage_client(sleep_spy: SleepSpy) -> AsyncIterator[httpx.AsyncClient]:
    upstream = ScriptedTransport(httpx.Response(503), repeat_last=True)
    app: FastAPI = create_app()

    @app.get("/_test/ctgov")
    async def fetch_from_ctgov() -> None:
        async with httpx.AsyncClient(transport=upstream.as_mock()) as http:
            client = ClinicalTrialsClient(http, base_url=TEST_BASE_URL, sleep_fn=sleep_spy)
            await client.fetch_studies()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_exhausted_retries_render_as_502_problem_details(
    ctgov_outage_client: httpx.AsyncClient, sleep_spy: SleepSpy
) -> None:
    response = await ctgov_outage_client.get("/_test/ctgov", headers={REQUEST_ID_HEADER: "req-ct"})
    body = response.json()

    assert response.status_code == 502
    assert response.headers["content-type"] == "application/problem+json"
    assert body["status"] == 502
    assert body["error_code"] == "CTGOV_UNAVAILABLE"
    assert body["detail"] == "ClinicalTrials.gov v2 unavailable after 4 attempts (HTTP 503)."
    assert body["request_id"] == "req-ct"
    assert response.headers[REQUEST_ID_HEADER] == "req-ct"
    assert sleep_spy.delays == [1.0, 2.0, 4.0]
