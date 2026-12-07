"""`/api/v1/patients` end-to-end via ASGITransport (US-2.1): real stack and Postgres."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import _get_embedding_client
from app.models import AuditLog, SyntheticPatient
from evals.helpers import (
    CORE_SCENARIOS_FIXTURE,
    ApiClientFactory,
    assert_problem,
    audit_actors,
    count_rows,
    seed_eligibility_fixtures,
)
from evals.openai_fakes import EmbeddingTransport, fake_embedding_client

PATIENTS_URL = "/api/v1/patients"
SEED_URL = f"{PATIENTS_URL}/seed"
GENERATE_URL = f"{PATIENTS_URL}/generate"


@pytest.fixture
async def api(api_client: ApiClientFactory) -> AsyncIterator[httpx.AsyncClient]:
    async with api_client() as client:
        yield client


def _fixture_payload() -> dict[str, Any]:
    return json.loads(CORE_SCENARIOS_FIXTURE.read_text())


def _fixture_ids() -> list[str]:
    return [patient["patient_id"] for patient in _fixture_payload()["patients"]]


N_PATIENTS = len(_fixture_ids())


async def _seed(
    api: httpx.AsyncClient,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return await api.post(SEED_URL, json=payload or _fixture_payload(), headers=headers)


# --- POST /seed -------------------------------------------------------------------------------


async def test_seed_creates_patients_and_audits_as_default_actor(
    api: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    response = await _seed(api)

    body = response.json()
    assert response.status_code == 200
    assert (body["seeded_count"], body["created_count"], body["updated_count"]) == (
        N_PATIENTS,
        N_PATIENTS,
        0,
    )
    assert "conditions" not in body["patients"][0]  # result uses lightweight summaries
    assert await count_rows(db_session, SyntheticPatient) == N_PATIENTS
    assert set(await audit_actors(db_session)) == {("system", "SEED_SERVICE")}


async def test_seed_records_actor_headers_and_reseed_reports_updates(
    api: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    headers = {"X-Actor-ID": "coordinator-7", "X-Actor-Role": "CLINICAL_COORDINATOR"}

    await _seed(api)
    response = await _seed(api, headers=headers)

    body = response.json()
    assert (body["created_count"], body["updated_count"]) == (0, N_PATIENTS)
    assert await count_rows(db_session, SyntheticPatient) == N_PATIENTS
    assert await count_rows(db_session, AuditLog) == 2 * N_PATIENTS
    assert set(await audit_actors(db_session)) == {
        ("system", "SEED_SERVICE"),
        ("coordinator-7", "CLINICAL_COORDINATOR"),
    }


async def test_seeded_events_are_visible_and_verified_in_audit_api(
    api: httpx.AsyncClient,
) -> None:
    await _seed(api)

    response = await api.get(
        "/api/v1/audit-logs", params={"action": "PATIENT_SEEDED", "entity_id": "SYNTH-PT-001"}
    )

    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["entity_type"] == "synthetic_patient"
    assert items[0]["integrity_verified"] is True


async def test_seed_rejects_stray_pii_field_without_echoing_it(
    api: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    payload = {"patients": [{"patient_id": "SYNTH-PT-900", "ssn": "000-00-0000"}]}

    response = await _seed(api, payload)

    body = assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
    assert "000-00-0000" not in response.text
    assert "ssn" in body["detail"]
    assert await count_rows(db_session, SyntheticPatient) == 0


async def test_seed_rejects_non_synthetic_patient_id(
    api: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    response = await _seed(api, {"patients": [{"patient_id": "MRN-12345"}]})

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
    assert "MRN-12345" not in response.text
    assert await count_rows(db_session, AuditLog) == 0


async def test_seed_rejects_oversized_actor_header(api: httpx.AsyncClient) -> None:
    response = await _seed(api, headers={"X-Actor-Role": "R" * 51})

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")


# --- POST /generate ---------------------------------------------------------------------------


async def test_generate_creates_patients_after_seeded_ones_and_returns_seed(
    api: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    await _seed(api)

    response = await api.post(GENERATE_URL, json={"scenario": "breast", "count": 4, "seed": 5})

    body = response.json()
    assert response.status_code == 200
    assert (body["created_count"], body["updated_count"], body["seed"]) == (4, 0, 5)
    first_new = N_PATIENTS + 1
    assert [p["patient_id"] for p in body["patients"]] == [
        f"SYNTH-PT-{n:03d}" for n in range(first_new, first_new + 4)
    ]
    listed = (await api.get(PATIENTS_URL, params={"limit": 100})).json()
    assert listed["total"] == N_PATIENTS + 4
    detail = (await api.get(f"{PATIENTS_URL}/SYNTH-PT-{first_new:03d}")).json()
    assert detail["sex"] == "FEMALE"
    assert detail["conditions"][0]["display"].startswith("Malignant neoplasm of breast")


async def test_generate_uses_defaults_and_records_actor_headers(
    api: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    default = await api.post(GENERATE_URL, json={})
    custom = await api.post(
        GENERATE_URL,
        json={"count": 1},
        headers={"X-Actor-ID": "recruiter-3", "X-Actor-Role": "CLINICAL_RECRUITER"},
    )

    assert default.json()["created_count"] == 10  # default count
    assert custom.status_code == 200
    assert set(await audit_actors(db_session)) == {
        ("system", "SEED_SERVICE"),
        ("recruiter-3", "CLINICAL_RECRUITER"),
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"count": 0},
        {"count": 101},
        {"scenario": "glioblastoma"},
        {"missing_workup_rate": 1.5},
        {"comorbidity_rate": -0.1},
        {"seed": -1},
        {"patient_names": ["x"]},
    ],
)
async def test_generate_rejects_invalid_requests(
    api: httpx.AsyncClient, db_session: AsyncSession, payload: dict[str, Any]
) -> None:
    response = await api.post(GENERATE_URL, json=payload)

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
    assert await count_rows(db_session, SyntheticPatient) == 0


# --- GET directory ----------------------------------------------------------------------------


async def test_list_patients_paginates_with_lightweight_summaries(
    api: httpx.AsyncClient,
) -> None:
    await _seed(api)

    response = await api.get(PATIENTS_URL, params={"limit": 3, "offset": 2})

    body = response.json()
    assert response.status_code == 200
    assert (body["total"], body["limit"], body["offset"], len(body["items"])) == (
        N_PATIENTS,
        3,
        2,
        3,
    )
    assert not {"conditions", "biomarkers", "lab_results", "medications"} & set(body["items"][0])


async def test_list_patients_newest_first(api: httpx.AsyncClient) -> None:
    await _seed(api)

    items = (await api.get(PATIENTS_URL, params={"limit": 100})).json()["items"]

    # Seeded in fixture order with the application clock, so the last one is the newest.
    assert [item["patient_id"] for item in items] == _fixture_ids()[::-1]


async def test_list_patients_defaults(api: httpx.AsyncClient) -> None:
    body = (await api.get(PATIENTS_URL)).json()

    assert body == {"items": [], "total": 0, "limit": 20, "offset": 0}


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
async def test_list_patients_rejects_out_of_range_pagination(
    api: httpx.AsyncClient, params: dict[str, int]
) -> None:
    assert_problem(await api.get(PATIENTS_URL, params=params), 422, "REQUEST_VALIDATION_ERROR")


# --- GET detail -------------------------------------------------------------------------------


async def test_get_patient_returns_full_profile(api: httpx.AsyncClient) -> None:
    await _seed(api)

    response = await api.get(f"{PATIENTS_URL}/SYNTH-PT-008")

    body = response.json()
    assert response.status_code == 200
    assert body["ecog_performance_status"] == 3
    assert body["conditions"] and body["lab_results"] and body["medications"]


async def test_get_unknown_patient_returns_404_problem_details(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{PATIENTS_URL}/SYNTH-PT-404")

    body = assert_problem(response, 404, "RESOURCE_NOT_FOUND")
    assert body["detail"] == "Synthetic patient SYNTH-PT-404 not found."


async def test_get_patient_rejects_oversized_id(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{PATIENTS_URL}/SYNTH-PT-{'9' * 60}")

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")


# --- GET /{patient_id}/candidate-trials (US-3.1) ----------------------------------------------


async def test_candidate_trials_lists_hard_rule_candidates_with_the_total(
    api_client: ApiClientFactory, db_session: AsyncSession
) -> None:
    await seed_eligibility_fixtures(db_session)  # female-only and all-comers trials, no vectors
    transport = EmbeddingTransport()
    overrides = {_get_embedding_client: lambda: fake_embedding_client(transport)}

    async with api_client(overrides) as api:
        female = await api.get(f"{PATIENTS_URL}/SYNTH-PT-001/candidate-trials", params={"limit": 1})
        male = await api.get(f"{PATIENTS_URL}/SYNTH-PT-006/candidate-trials")

    body = female.json()
    assert female.status_code == 200
    assert (body["total"], body["limit"], body["offset"], len(body["items"])) == (2, 1, 0, 1)
    assert (body["ranking_applied"], body["ranked_total"]) == (True, 0)
    assert body["items"][0]["is_ranked"] is False
    # SYNTH-PT-006 is male: the female-only trial is excluded by a hard rule.
    assert [item["nct_id"] for item in male.json()["items"]] == ["NCT09990002"]


async def test_candidate_trials_without_openai_are_listed_unranked(
    api: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    await seed_eligibility_fixtures(db_session)

    response = await api.get(f"{PATIENTS_URL}/SYNTH-PT-001/candidate-trials")

    body = response.json()
    assert response.status_code == 200
    assert (body["total"], body["ranking_applied"]) == (2, False)


async def test_candidate_trials_for_unknown_patient_is_404(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{PATIENTS_URL}/SYNTH-PT-999/candidate-trials")

    assert_problem(response, 404, "RESOURCE_NOT_FOUND")


async def test_candidate_trials_rejects_out_of_range_paging(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{PATIENTS_URL}/SYNTH-PT-001/candidate-trials", params={"limit": 0})

    assert response.status_code == 422
