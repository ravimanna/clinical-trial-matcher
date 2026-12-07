"""`/api/v1/eligibility` end-to-end via ASGITransport (US-2.4, US-3.3): real stack, fake OpenAI."""

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import _get_embedding_client, _get_llm_clinical_reasoner
from app.models import AuditLog, TrialMatch
from evals.ctgov_fakes import ScriptedTransport
from evals.helpers import (
    ALL_COMERS_STUDY_NCT_ID,
    CORE_SCENARIOS_FIXTURE,
    FEMALE_STUDY_NCT_ID,
    ApiClientFactory,
    assert_problem,
    count_rows,
    seed_eligibility_fixtures,
)
from evals.openai_fakes import (
    ELIGIBLE_PAYLOAD,
    MISSING_LVEF_PAYLOAD,
    TEST_MODEL,
    PatientKeyedChatTransport,
    TrialKeyedChatTransport,
    chat_completion_response,
    fake_reasoner,
    openai_error_response,
)

EVALUATE_URL = "/api/v1/eligibility/evaluate"
MATCHES_URL = "/api/v1/eligibility/matches"
SCREENINGS_URL = "/api/v1/eligibility/cohort-screenings"
SEARCHES_URL = "/api/v1/eligibility/patient-searches"

# Evaluations must be attributable to a person; the clients below send this unless a test
# deliberately omits it.
ACTOR_HEADERS = {"X-Actor-ID": "coordinator-7"}

ApiWithLlm = Callable[[ScriptedTransport], AbstractAsyncContextManager[httpx.AsyncClient]]


@pytest.fixture
async def seeded(db_session: AsyncSession) -> AsyncSession:
    await seed_eligibility_fixtures(db_session)
    return db_session


@asynccontextmanager
async def _attributed(
    client_cm: AbstractAsyncContextManager[httpx.AsyncClient],
) -> AsyncIterator[httpx.AsyncClient]:
    async with client_cm as client:
        client.headers.update(ACTOR_HEADERS)
        yield client


@pytest.fixture
def api_with_llm(api_client: ApiClientFactory) -> ApiWithLlm:
    """An attributed API client whose LLM reasoner talks to the given scripted transport."""

    def _client(transport: ScriptedTransport) -> AbstractAsyncContextManager[httpx.AsyncClient]:
        return _attributed(
            api_client({_get_llm_clinical_reasoner: lambda: fake_reasoner(transport)})
        )

    return _client


@pytest.fixture
async def api_without_llm(api_client: ApiClientFactory) -> AsyncIterator[httpx.AsyncClient]:
    """No override: ASGITransport skips lifespan, exactly like an app with OPENAI_API_KEY unset."""
    async with _attributed(api_client()) as client:
        yield client


def _body(patient_id: str, nct_id: str = FEMALE_STUDY_NCT_ID, **fields: Any) -> dict[str, Any]:
    return {"patient_id": patient_id, "nct_id": nct_id, **fields}


# --- POST /evaluate ---------------------------------------------------------------------------


async def test_evaluate_returns_match_and_audits_actor_with_default_coordinator_role(
    seeded: AsyncSession, api_with_llm: ApiWithLlm
) -> None:
    transport = ScriptedTransport(chat_completion_response(MISSING_LVEF_PAYLOAD))

    async with api_with_llm(transport) as api:
        response = await api.post(EVALUATE_URL, json=_body("SYNTH-PT-002"))

    body = response.json()
    assert response.status_code == 200
    assert (body["patient_id"], body["nct_id"]) == ("SYNTH-PT-002", FEMALE_STUDY_NCT_ID)
    assert body["study_brief_title"] == f"Synthetic Study {FEMALE_STUDY_NCT_ID}"
    assert body["overall_status"] == "POTENTIALLY_ELIGIBLE"
    assert body["model_reported_confidence"] == MISSING_LVEF_PAYLOAD["model_reported_confidence"]
    assert (body["is_stale"], body["review_status"]) == (False, "PENDING_REVIEW")
    assert body["llm_model"] == TEST_MODEL
    assert len(body["clause_evaluations"]) == 4
    internal = {"synthetic_patient_id", "study_id", "study_last_synced_at", "patient_updated_at"}
    assert not internal & body.keys()
    entry = await seeded.scalar(select(AuditLog))
    assert entry is not None
    assert (entry.actor_id, entry.actor_role, entry.action) == (
        "coordinator-7",
        "COORDINATOR",
        "MATCH_EVALUATED",
    )


async def test_evaluate_without_actor_id_is_422_and_writes_nothing(
    seeded: AsyncSession, api_client: ApiClientFactory
) -> None:
    transport = ScriptedTransport()

    async with api_client({_get_llm_clinical_reasoner: lambda: fake_reasoner(transport)}) as api:
        response = await api.post(
            EVALUATE_URL, json=_body("SYNTH-PT-001"), headers={"X-Actor-Role": "COORDINATOR"}
        )

    assert response.status_code == 422
    assert transport.requests == []
    assert await count_rows(seeded, TrialMatch) == 0
    assert await count_rows(seeded, AuditLog) == 0


async def test_evaluate_records_actor_headers(
    seeded: AsyncSession, api_with_llm: ApiWithLlm
) -> None:
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))
    headers = {"X-Actor-ID": "dr-synthetic", "X-Actor-Role": "PHYSICIAN"}

    async with api_with_llm(transport) as api:
        response = await api.post(EVALUATE_URL, json=_body("SYNTH-PT-001"), headers=headers)

    assert response.status_code == 200
    entry = await seeded.scalar(select(AuditLog))
    assert entry is not None
    assert (entry.actor_id, entry.actor_role) == ("dr-synthetic", "PHYSICIAN")


async def test_prefilter_exclusion_works_without_openai_configured(
    seeded: AsyncSession, api_without_llm: httpx.AsyncClient
) -> None:
    response = await api_without_llm.post(EVALUATE_URL, json=_body("SYNTH-PT-006"))

    body = response.json()
    assert response.status_code == 200
    assert body["overall_status"] == "INELIGIBLE"
    assert body["prefilter_exclusion_reasons"] == ["SEX_MISMATCH"]
    assert body["llm_model"] is None


async def test_llm_evaluation_without_openai_configured_is_502(
    seeded: AsyncSession, api_without_llm: httpx.AsyncClient
) -> None:
    response = await api_without_llm.post(EVALUATE_URL, json=_body("SYNTH-PT-001"))

    assert_problem(response, 502, "OPENAI_UNAVAILABLE")


@pytest.mark.parametrize(
    ("patient_id", "nct_id"),
    [("SYNTH-PT-999", FEMALE_STUDY_NCT_ID), ("SYNTH-PT-001", "NCT09999999")],
    ids=["unknown-patient", "unknown-study"],
)
async def test_unknown_patient_or_study_is_404(
    seeded: AsyncSession, api_without_llm: httpx.AsyncClient, patient_id: str, nct_id: str
) -> None:
    response = await api_without_llm.post(EVALUATE_URL, json=_body(patient_id, nct_id))

    assert_problem(response, 404, "RESOURCE_NOT_FOUND")


@pytest.mark.parametrize(
    "payload",
    [
        _body("PT-001"),
        _body("SYNTH-PT-001", "NCT123"),
        _body("SYNTH-PT-001", "nct09990001"),
        _body("SYNTH-PT-001", force_llm="sometimes"),
        _body("SYNTH-PT-001", mrn="123-45-6789"),
    ],
    ids=["non-synthetic-id", "short-nct", "lowercase-nct", "bad-force-llm", "unknown-field"],
)
async def test_malformed_request_is_422(
    seeded: AsyncSession, api_without_llm: httpx.AsyncClient, payload: dict[str, Any]
) -> None:
    response = await api_without_llm.post(EVALUATE_URL, json=payload)

    assert response.status_code == 422


async def test_upstream_failure_is_502_and_writes_nothing(
    seeded: AsyncSession, api_with_llm: ApiWithLlm
) -> None:
    transport = ScriptedTransport(openai_error_response(429, "rate_limit_exceeded", "slow down"))

    async with api_with_llm(transport) as api:
        response = await api.post(EVALUATE_URL, json=_body("SYNTH-PT-001"))

    body = assert_problem(response, 502, "OPENAI_UNAVAILABLE")
    assert "slow down" not in body["detail"]
    assert await count_rows(seeded, TrialMatch) == 0
    assert await count_rows(seeded, AuditLog) == 0


async def test_failed_reevaluation_keeps_the_previous_match(
    seeded: AsyncSession, api_with_llm: ApiWithLlm
) -> None:
    transport = ScriptedTransport(
        chat_completion_response(ELIGIBLE_PAYLOAD),
        chat_completion_response(None, refusal="I can't help."),
    )

    async with api_with_llm(transport) as api:
        first = await api.post(EVALUATE_URL, json=_body("SYNTH-PT-001"))
        second = await api.post(EVALUATE_URL, json=_body("SYNTH-PT-001"))

    assert first.status_code == 200
    assert_problem(second, 502, "OPENAI_INVALID_RESPONSE")
    stored = await seeded.scalar(select(TrialMatch).execution_options(populate_existing=True))
    assert stored is not None and stored.overall_status == "ELIGIBLE"
    assert await count_rows(seeded, AuditLog) == 1


# --- GET /matches -----------------------------------------------------------------------------


@pytest.fixture
async def three_matches(
    seeded: AsyncSession, api_with_llm: ApiWithLlm
) -> AsyncIterator[httpx.AsyncClient]:
    """PT-001 ELIGIBLE and PT-002 POTENTIALLY_ELIGIBLE (female study), PT-006 INELIGIBLE."""
    transport = ScriptedTransport(
        chat_completion_response(ELIGIBLE_PAYLOAD),
        chat_completion_response(MISSING_LVEF_PAYLOAD),
    )
    async with api_with_llm(transport) as api:
        for patient_id in ("SYNTH-PT-001", "SYNTH-PT-002", "SYNTH-PT-006"):
            response = await api.post(EVALUATE_URL, json=_body(patient_id))
            assert response.status_code == 200
        yield api


@pytest.mark.parametrize(
    ("params", "expected_patients"),
    [
        ({}, {"SYNTH-PT-001", "SYNTH-PT-002", "SYNTH-PT-006"}),
        ({"patient_id": "SYNTH-PT-002"}, {"SYNTH-PT-002"}),
        ({"nct_id": FEMALE_STUDY_NCT_ID}, {"SYNTH-PT-001", "SYNTH-PT-002", "SYNTH-PT-006"}),
        ({"nct_id": ALL_COMERS_STUDY_NCT_ID}, set()),
        ({"overall_status": "INELIGIBLE"}, {"SYNTH-PT-006"}),
        ({"overall_status": "ELIGIBLE", "patient_id": "SYNTH-PT-002"}, set()),
    ],
)
async def test_list_filters_matches(
    three_matches: httpx.AsyncClient, params: dict[str, str], expected_patients: set[str]
) -> None:
    response = await three_matches.get(MATCHES_URL, params=params)

    body = response.json()
    assert response.status_code == 200
    assert body["total"] == len(expected_patients)
    assert {item["patient_id"] for item in body["items"]} == expected_patients


async def test_list_pages_deterministically_and_omits_clause_detail(
    three_matches: httpx.AsyncClient,
) -> None:
    pages = [
        (await three_matches.get(MATCHES_URL, params={"limit": 2, "offset": offset})).json()
        for offset in (0, 2)
    ]

    assert [page["total"] for page in pages] == [3, 3]
    ids = [item["id"] for page in pages for item in page["items"]]
    assert len(ids) == len(set(ids)) == 3
    item = pages[0]["items"][0]
    assert "clause_evaluations" not in item and "summary_rationale" not in item
    assert "evaluated_criteria" not in item and "evaluated_criteria_raw" not in item
    # Newest first: the last evaluation (PT-006) heads the list.
    assert item["patient_id"] == "SYNTH-PT-006"


@pytest.mark.parametrize(
    "params",
    [
        {"overall_status": "MAYBE"},
        {"patient_id": "X" * 65},
        {"nct_id": "N" * 21},
        {"limit": 0},
        # Malformed IDs are invalid input, as in the evaluate request and the detail paths.
        {"patient_id": "MRN-12345"},
        {"nct_id": "nct123"},
    ],
    ids=[
        "bad-status",
        "long-patient-id",
        "long-nct-id",
        "zero-limit",
        "malformed-patient-id",
        "malformed-nct-id",
    ],
)
async def test_list_rejects_invalid_filters(
    api_without_llm: httpx.AsyncClient, params: dict[str, Any]
) -> None:
    response = await api_without_llm.get(MATCHES_URL, params=params)

    assert response.status_code == 422


# --- GET /matches/{match_id} ------------------------------------------------------------------


async def test_match_detail_returns_the_chart_as_evaluated_without_location(
    seeded: AsyncSession, api_with_llm: ApiWithLlm
) -> None:
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))
    async with api_with_llm(transport) as api:
        # Re-seed through the API, so the chart versions are in the audit ledger as in production.
        seed = await api.post(
            "/api/v1/patients/seed",
            content=CORE_SCENARIOS_FIXTURE.read_bytes(),
            headers={"Content-Type": "application/json"},
        )
        assert seed.status_code == 200
        match_id = (await api.post(EVALUATE_URL, json=_body("SYNTH-PT-001"))).json()["id"]

        response = await api.get(f"{MATCHES_URL}/{match_id}")

    body = response.json()
    assert response.status_code == 200
    assert body["evaluated_patient_chart"]["patient_id"] == "SYNTH-PT-001"
    assert body["evaluated_patient_chart_verified"] is True
    assert (
        not {"city", "zip_code", "latitude", "longitude"} & body["evaluated_patient_chart"].keys()
    )
    assert [c["criterion_id"] for c in body["evaluated_criteria"]] == ["I1", "I2", "I3", "E1"]
    assert body["criteria_changed_since_evaluation"] is False
    assert body["patient_chart_changed_since_evaluation"] is False
    # The fixture study is written without the audit, so it is fingerprinted but unreferenced.
    assert (body["evaluated_study"], body["evaluated_study_verified"]) == (None, False)
    assert body["evaluated_study_sha256"] is not None
    assert body["study_changed_since_evaluation"] is False


async def test_unknown_match_detail_is_404(api_without_llm: httpx.AsyncClient) -> None:
    response = await api_without_llm.get(f"{MATCHES_URL}/{uuid.uuid4()}")

    assert_problem(response, 404, "RESOURCE_NOT_FOUND")


async def test_malformed_match_id_is_422(api_without_llm: httpx.AsyncClient) -> None:
    response = await api_without_llm.get(f"{MATCHES_URL}/not-a-uuid")

    assert response.status_code == 422


# --- POST /cohort-screenings (US-3.3) --------------------------------------------------------


def _screening_client(
    api_client: ApiClientFactory, transport: PatientKeyedChatTransport | TrialKeyedChatTransport
) -> AbstractAsyncContextManager[httpx.AsyncClient]:
    return api_client(
        {
            _get_llm_clinical_reasoner: lambda: fake_reasoner(transport),
            _get_embedding_client: lambda: None,
        }
    )


async def test_screening_returns_the_shortlist_and_audits_the_recruiter(
    seeded: AsyncSession, api_client: ApiClientFactory
) -> None:
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    async with _screening_client(api_client, transport) as api:
        response = await api.post(
            SCREENINGS_URL,
            json={"nct_id": FEMALE_STUDY_NCT_ID, "max_candidates": 4},
            headers={"X-Actor-ID": "recruiter-3", "X-Actor-Role": "RECRUITER"},
        )

    assert response.status_code == 200
    body = response.json()
    assert (body["registry_total"], body["excluded_count"], body["candidate_total"]) == (10, 4, 6)
    assert (body["evaluated_count"], body["not_evaluated_count"]) == (4, 2)
    assert body["excluded_by_reason"] == {"SEX_MISMATCH": 4}
    assert body["distance_basis"] == "STRAIGHT_LINE_MILES"
    assert [entry["patient_id"] for entry in body["shortlist"]] == [
        "SYNTH-PT-001",
        "SYNTH-PT-002",
        "SYNTH-PT-004",
        "SYNTH-PT-007",
    ]
    assert {entry["review_status"] for entry in body["shortlist"]} == {"PENDING_REVIEW"}
    assert all("model_reported_confidence" not in entry for entry in body["shortlist"])
    actors = (await seeded.execute(select(AuditLog.action, AuditLog.actor_id))).all()
    assert sorted(set(actors)) == [
        ("COHORT_SCREENING", "recruiter-3"),
        ("MATCH_EVALUATED", "recruiter-3"),
    ]


async def test_screening_without_actor_is_422_and_writes_nothing(
    seeded: AsyncSession, api_client: ApiClientFactory
) -> None:
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    async with _screening_client(api_client, transport) as api:
        response = await api.post(SCREENINGS_URL, json={"nct_id": FEMALE_STUDY_NCT_ID})

    assert response.status_code == 422
    assert transport.patient_ids == []
    assert await count_rows(seeded, TrialMatch) == 0
    assert await count_rows(seeded, AuditLog) == 0


async def test_screening_unknown_trial_is_404(
    seeded: AsyncSession, api_without_llm: httpx.AsyncClient
) -> None:
    response = await api_without_llm.post(SCREENINGS_URL, json={"nct_id": "NCT09999999"})

    assert_problem(response, 404, "RESOURCE_NOT_FOUND")
    assert await count_rows(seeded, AuditLog) == 0


@pytest.mark.parametrize(
    "body",
    [
        {"nct_id": "nct123"},
        {"nct_id": FEMALE_STUDY_NCT_ID, "max_candidates": 0},
        {"nct_id": FEMALE_STUDY_NCT_ID, "max_candidates": 51},
        {"nct_id": FEMALE_STUDY_NCT_ID, "radius_miles": 0},
        {"nct_id": FEMALE_STUDY_NCT_ID, "radius_miles": 501},
        {"nct_id": FEMALE_STUDY_NCT_ID, "force_llm": True},
    ],
)
async def test_screening_rejects_invalid_requests(
    api_without_llm: httpx.AsyncClient, body: dict[str, Any]
) -> None:
    response = await api_without_llm.post(SCREENINGS_URL, json=body)

    assert response.status_code == 422


# --- POST /patient-searches (US-3.4) ---------------------------------------------------------


async def test_patient_search_returns_results_and_audits_the_coordinator(
    seeded: AsyncSession, api_client: ApiClientFactory
) -> None:
    transport = TrialKeyedChatTransport(
        {ALL_COMERS_STUDY_NCT_ID: chat_completion_response(MISSING_LVEF_PAYLOAD)},
        default=ELIGIBLE_PAYLOAD,
    )

    async with _screening_client(api_client, transport) as api:
        response = await api.post(
            SEARCHES_URL,
            json={"patient_id": "SYNTH-PT-001", "max_trials": 1},
            headers={"X-Actor-ID": "coordinator-4"},
        )
        again = await api.post(
            SEARCHES_URL,
            json={"patient_id": "SYNTH-PT-001", "max_trials": 1},
            headers={"X-Actor-ID": "coordinator-4"},
        )

    assert response.status_code == again.status_code == 200
    body, second = response.json(), again.json()
    assert (body["candidate_total"], body["evaluated_count"], body["not_evaluated_count"]) == (
        2,
        1,
        1,
    )
    assert body["ranking_applied"] is False
    assert body["distance_basis"] == "STRAIGHT_LINE_MILES"
    assert (second["reused_count"], second["evaluated_count"]) == (1, 1)
    assert [r["overall_status"] for r in second["results"]] == [
        "ELIGIBLE",
        "POTENTIALLY_ELIGIBLE",
    ]
    assert {r["review_status"] for r in second["results"]} == {"PENDING_REVIEW"}
    assert all("model_reported_confidence" not in r for r in second["results"])
    actors = (await seeded.execute(select(AuditLog.action, AuditLog.actor_id))).all()
    assert sorted(set(actors)) == [
        ("MATCH_EVALUATED", "coordinator-4"),
        ("PATIENT_SEARCH", "coordinator-4"),
    ]


async def test_patient_search_without_actor_is_422_and_writes_nothing(
    seeded: AsyncSession, api_client: ApiClientFactory
) -> None:
    transport = TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    async with _screening_client(api_client, transport) as api:
        response = await api.post(SEARCHES_URL, json={"patient_id": "SYNTH-PT-001"})

    assert response.status_code == 422
    assert transport.nct_ids == []
    assert await count_rows(seeded, TrialMatch) == 0
    assert await count_rows(seeded, AuditLog) == 0


async def test_patient_search_for_an_unknown_patient_is_404(
    seeded: AsyncSession, api_without_llm: httpx.AsyncClient
) -> None:
    response = await api_without_llm.post(SEARCHES_URL, json={"patient_id": "SYNTH-PT-999"})

    assert_problem(response, 404, "RESOURCE_NOT_FOUND")
    assert await count_rows(seeded, AuditLog) == 0


@pytest.mark.parametrize(
    "body",
    [
        {"patient_id": "PT-001"},
        {"patient_id": "SYNTH-PT-001", "max_trials": 0},
        {"patient_id": "SYNTH-PT-001", "max_trials": 51},
        {"patient_id": "SYNTH-PT-001", "radius_miles": 0},
        {"patient_id": "SYNTH-PT-001", "radius_miles": 501},
        {"patient_id": "SYNTH-PT-001", "top_k": 5},
    ],
)
async def test_patient_search_rejects_invalid_requests(
    api_without_llm: httpx.AsyncClient, body: dict[str, Any]
) -> None:
    response = await api_without_llm.post(SEARCHES_URL, json=body)

    assert response.status_code == 422
