"""`/api/v1/studies` end-to-end via ASGITransport (US-1.2, US-1.4, US-1.5).

Real routers, services, repositories, and Postgres; only ClinicalTrials.gov is replaced, by
overriding the private client factory in DI with a scripted-transport client.
"""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import _get_clinical_trials_client, _get_embedding_client
from app.core.middleware import REQUEST_ID_HEADER
from app.models import Study, StudyCriteriaEmbedding
from app.repositories import SyntheticPatientRepository
from app.schemas import SyntheticPatientUpsertInput
from evals.ctgov_fakes import (
    ScriptedTransport,
    SleepSpy,
    ctgov_location,
    ctgov_page,
    ctgov_study,
    fake_ctgov_client,
)
from evals.helpers import (
    ApiClientFactory,
    assert_problem,
    audit_actors,
    core_patient,
    count_rows,
)
from evals.openai_fakes import EmbeddingTransport, fake_embedding_client


def _sample_page() -> httpx.Response:
    return ctgov_page(
        ctgov_study(
            "NCT09990001",
            locations=[
                ctgov_location(
                    "Synthetic General Hospital",
                    status="RECRUITING",
                    zip="02114",
                    geoPoint={"lat": 42.36, "lon": -71.06},
                    contacts=[{"name": "Alex Example", "email": "alex@example.org"}],
                )
            ],
        ),
        ctgov_study("NCT09990002"),
    )


@pytest.fixture
def upstream() -> ScriptedTransport:
    return ScriptedTransport()


@pytest.fixture
async def api(
    upstream: ScriptedTransport, api_client: ApiClientFactory
) -> AsyncIterator[httpx.AsyncClient]:
    overrides = {_get_clinical_trials_client: lambda: fake_ctgov_client(upstream, SleepSpy())}
    async with api_client(overrides) as client:
        yield client


async def _ingest(
    api: httpx.AsyncClient,
    *,
    json: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return await api.post("/api/v1/studies/ingest", json=json or {}, headers=headers)


# --- POST /ingest -----------------------------------------------------------------------------


async def test_ingest_returns_summary_and_audits_as_default_actor(
    api: httpx.AsyncClient, upstream: ScriptedTransport, db_session: AsyncSession
) -> None:
    upstream.enqueue(_sample_page())

    response = await _ingest(api)

    assert response.status_code == 200
    assert response.json() == {
        "fetched": 2,
        "created": 2,
        "updated": 0,
        "nct_ids": ["NCT09990001", "NCT09990002"],
        # No OpenAI under test: ingestion succeeds and both trials wait for a refresh.
        "embedded": 0,
        "embedding_pending": 2,
    }
    assert set(await audit_actors(db_session)) == {("system", "INGESTION_SERVICE")}


async def test_ingest_records_actor_headers_in_audit_log(
    api: httpx.AsyncClient, upstream: ScriptedTransport, db_session: AsyncSession
) -> None:
    upstream.enqueue(_sample_page())

    response = await _ingest(
        api, headers={"X-Actor-ID": "coordinator-7", "X-Actor-Role": "CLINICAL_COORDINATOR"}
    )

    assert response.status_code == 200
    assert await audit_actors(db_session) == [("coordinator-7", "CLINICAL_COORDINATOR")] * 2


async def test_ingest_forwards_body_filters_to_ctgov(
    api: httpx.AsyncClient, upstream: ScriptedTransport
) -> None:
    upstream.enqueue(ctgov_page())

    response = await _ingest(
        api, json={"condition": "breast cancer", "intervention": "drug x", "page_size": 50}
    )

    assert response.json()["fetched"] == 0
    params = upstream.requests[0].url.params
    assert (params["query.cond"], params["query.intr"], params["pageSize"]) == (
        "breast cancer",
        "drug x",
        "50",
    )


async def test_reingest_reports_updates(
    api: httpx.AsyncClient, upstream: ScriptedTransport
) -> None:
    upstream.enqueue(_sample_page(), _sample_page())

    await _ingest(api)
    response = await _ingest(api)

    assert {k: response.json()[k] for k in ("created", "updated")} == {"created": 0, "updated": 2}


@pytest.mark.parametrize("page_size", [0, 51])
async def test_ingest_rejects_out_of_range_page_size(
    api: httpx.AsyncClient, upstream: ScriptedTransport, page_size: int
) -> None:
    response = await _ingest(api, json={"page_size": page_size})

    body = assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
    assert "page_size" in body["detail"]
    assert upstream.requests == []


async def test_ingest_rejects_oversized_actor_header(
    api: httpx.AsyncClient, upstream: ScriptedTransport
) -> None:
    response = await _ingest(api, headers={"X-Actor-ID": "a" * 101})

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
    assert upstream.requests == []


async def test_upstream_outage_returns_502_problem_details_and_writes_nothing(
    api: httpx.AsyncClient, upstream: ScriptedTransport, db_session: AsyncSession
) -> None:
    upstream.enqueue(httpx.Response(503), repeat_last=True)

    response = await _ingest(api, headers={REQUEST_ID_HEADER: "req-outage"})

    body = assert_problem(response, 502, "CTGOV_UNAVAILABLE")
    assert body["detail"] == "ClinicalTrials.gov v2 unavailable after 4 attempts (HTTP 503)."
    assert body["request_id"] == "req-outage"
    assert response.headers[REQUEST_ID_HEADER] == "req-outage"
    assert await count_rows(db_session, Study) == 0


# --- GET catalog ------------------------------------------------------------------------------


async def test_list_studies_paginates(api: httpx.AsyncClient, upstream: ScriptedTransport) -> None:
    upstream.enqueue(_sample_page())
    await _ingest(api)

    response = await api.get("/api/v1/studies", params={"limit": 1, "offset": 1})

    body = response.json()
    assert response.status_code == 200
    assert (body["total"], body["limit"], body["offset"]) == (2, 1, 1)
    assert [item["nct_id"] for item in body["items"]] == ["NCT09990001"]
    assert "study_facilities" not in body["items"][0]  # summaries stay lightweight


async def test_list_studies_defaults(api: httpx.AsyncClient) -> None:
    body = (await api.get("/api/v1/studies")).json()

    assert body == {"items": [], "total": 0, "limit": 20, "offset": 0}


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
async def test_list_studies_rejects_out_of_range_pagination(
    api: httpx.AsyncClient, params: dict[str, int]
) -> None:
    response = await api.get("/api/v1/studies", params=params)

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")


async def test_get_study_returns_nested_facilities(
    api: httpx.AsyncClient, upstream: ScriptedTransport
) -> None:
    upstream.enqueue(_sample_page())
    await _ingest(api)

    response = await api.get("/api/v1/studies/NCT09990001")

    body = response.json()
    assert response.status_code == 200
    assert body["nct_id"] == "NCT09990001"
    assert "criteria_embedding" not in body
    [link] = body["study_facilities"]
    assert (link["recruitment_status"], link["local_contact_email"]) == (
        "RECRUITING",
        "alex@example.org",
    )
    facility = link["facility"]
    assert (facility["facility_name"], facility["zip_code"]) == (
        "Synthetic General Hospital",
        "02114",
    )
    assert (facility["latitude"], facility["longitude"]) == (42.36, -71.06)
    assert len(facility["canonical_key"]) == 64


async def test_get_unknown_study_returns_404_problem_details(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/v1/studies/NCT00000000", headers={REQUEST_ID_HEADER: "req-404"})

    body = assert_problem(response, 404, "RESOURCE_NOT_FOUND")
    assert body["detail"] == "Study NCT00000000 not found."
    assert body["request_id"] == "req-404"


@pytest.mark.parametrize(
    "nct_id",
    ["not-an-id", "nct09990001", "NCT123", "NCT099900011", "N" * 10_000],
    ids=["free-text", "lowercase", "too-short", "too-long", "oversized"],
)
async def test_get_study_rejects_malformed_nct_id_as_invalid_input(
    api: httpx.AsyncClient, nct_id: str
) -> None:
    response = await api.get(f"/api/v1/studies/{nct_id}")

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")


# --- POST /embeddings/refresh (US-3.1) --------------------------------------------------------

REFRESH_URL = "/api/v1/studies/embeddings/refresh"


async def test_refresh_embeds_trials_left_pending_by_ingestion(
    api_client: ApiClientFactory, upstream: ScriptedTransport
) -> None:
    upstream.enqueue(_sample_page())
    transport = EmbeddingTransport()
    ctgov = {_get_clinical_trials_client: lambda: fake_ctgov_client(upstream, SleepSpy())}

    async with api_client(ctgov) as api:
        ingested = await _ingest(api)  # no OpenAI configured: both trials pending
    embedder = {_get_embedding_client: lambda: fake_embedding_client(transport)}
    async with api_client(ctgov | embedder) as api:
        refreshed = await api.post(REFRESH_URL, json={"limit": 5})

    assert ingested.json()["embedding_pending"] == 2
    assert refreshed.status_code == 200
    assert refreshed.json() == {"examined": 2, "refreshed": 2, "pending": 0}


async def test_refresh_without_openai_is_502_and_writes_nothing(
    api: httpx.AsyncClient, upstream: ScriptedTransport, db_session: AsyncSession
) -> None:
    upstream.enqueue(_sample_page())
    await _ingest(api)

    response = await api.post(REFRESH_URL, json={})

    assert_problem(response, 502, "OPENAI_UNAVAILABLE")
    assert await count_rows(db_session, StudyCriteriaEmbedding) == 0


async def test_refresh_needs_no_clinical_trials_fake(api_client: ApiClientFactory) -> None:
    # The refresh never calls ClinicalTrials.gov, so a test app that fakes only the AI provider
    # must not 500 for want of the lifespan's HTTP client (US-5.1).
    transport = EmbeddingTransport()
    embedder = {_get_embedding_client: lambda: fake_embedding_client(transport)}

    async with api_client(embedder) as api:
        refreshed = await api.post(REFRESH_URL, json={"limit": 5})

    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json() == {"examined": 0, "refreshed": 0, "pending": 0}


@pytest.mark.parametrize("limit", [0, 201])
async def test_refresh_rejects_out_of_range_limit(api: httpx.AsyncClient, limit: int) -> None:
    response = await api.post(REFRESH_URL, json={"limit": limit})

    assert response.status_code == 422


# --- GET /{nct_id}/sites (US-3.2) -------------------------------------------------------------

SITES_URL = "/api/v1/studies/NCT09990001/sites"
LOCATED_PATIENT_ID = "SYNTH-PT-311"


async def _ingest_with_located_patient(
    api: httpx.AsyncClient, upstream: ScriptedTransport, db_session: AsyncSession
) -> None:
    """Ingest the sample page (one Boston site) and store a patient in Boston."""
    upstream.enqueue(_sample_page())
    await _ingest(api)
    data = core_patient("SYNTH-PT-001").model_dump(mode="json") | {
        "patient_id": LOCATED_PATIENT_ID,
        "latitude": 42.3601,
        "longitude": -71.0589,
    }
    await SyntheticPatientRepository(db_session).upsert_patient(
        SyntheticPatientUpsertInput.model_validate(data)
    )
    await db_session.commit()


async def test_study_sites_report_straight_line_distance_from_the_patient(
    api: httpx.AsyncClient, upstream: ScriptedTransport, db_session: AsyncSession
) -> None:
    await _ingest_with_located_patient(api, upstream, db_session)

    response = await api.get(SITES_URL, params={"patient_id": LOCATED_PATIENT_ID})

    body = response.json()
    assert response.status_code == 200
    assert (body["distance_basis"], body["radius_miles"], body["patient_location_known"]) == (
        "STRAIGHT_LINE_MILES",
        100,
        True,
    )
    [site] = body["items"]
    assert (site["facility_name"], site["distance_status"]) == (
        "Synthetic General Hospital",
        "MEASURED",
    )
    assert site["distance_miles"] < 1
    assert "latitude" not in body and "latitude" not in site


@pytest.mark.parametrize(
    ("url", "patient_id", "detail"),
    [
        (SITES_URL, "SYNTH-PT-399", "Synthetic patient SYNTH-PT-399 not found."),
        ("/api/v1/studies/NCT09990399/sites", LOCATED_PATIENT_ID, "Study NCT09990399 not found."),
    ],
    ids=["unknown-patient", "unknown-study"],
)
async def test_study_sites_for_unknown_study_or_patient_is_404(
    api: httpx.AsyncClient,
    upstream: ScriptedTransport,
    db_session: AsyncSession,
    url: str,
    patient_id: str,
    detail: str,
) -> None:
    await _ingest_with_located_patient(api, upstream, db_session)

    response = await api.get(url, params={"patient_id": patient_id})

    assert assert_problem(response, 404, "RESOURCE_NOT_FOUND")["detail"] == detail


@pytest.mark.parametrize(
    "params",
    [
        {"patient_id": LOCATED_PATIENT_ID, "radius_miles": 0},
        {"patient_id": LOCATED_PATIENT_ID, "radius_miles": 501},
        {"patient_id": "not-a-patient"},
        {},
    ],
    ids=["zero-radius", "radius-above-cap", "malformed-patient", "no-patient"],
)
async def test_study_sites_reject_invalid_radius_or_patient(
    api: httpx.AsyncClient, params: dict[str, Any]
) -> None:
    response = await api.get(SITES_URL, params=params)

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
