"""CandidateTrialService (US-3.1) against real Postgres and a scripted OpenAI embeddings API.

Each test runs in the conftest per-test transaction; `commit()` only releases a savepoint.
"""

import json
import logging
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ResourceNotFoundError
from app.domain.candidate_trials import embedding_source_sha256, trial_embedding_text
from app.domain.eligibility_prefilter import RECRUITING_STATUS, evaluate_prefilter
from app.repositories import (
    StudyCriteriaEmbeddingRepository,
    StudyRepository,
    SyntheticPatientRepository,
)
from app.schemas import (
    MissingDemographic,
    PatientClinicalContext,
    StudyEmbeddingSource,
    StudyEvaluationRecord,
    SyntheticPatientUpsertInput,
)
from app.services import CandidateTrialService
from evals.helpers import core_patient, eligibility_study, load_core_scenarios
from evals.openai_fakes import (
    TEST_EMBEDDING_MODEL,
    EmbeddingTransport,
    fake_embedding_client,
    openai_error_response,
)

# Trials covering every hard rule and the registry's messier spellings. The SQL step may keep
# more than the rules admit, never fewer.
PARITY_STUDIES: dict[str, dict[str, Any]] = {
    "NCT00000101": {},
    "NCT00000102": {"overall_status": "COMPLETED"},
    "NCT00000103": {"overall_status": "NOT_YET_RECRUITING"},
    "NCT00000104": {"overall_status": " recruiting "},
    "NCT00000105": {"min_age_years": 60, "max_age_years": None},
    "NCT00000106": {"min_age_years": None, "max_age_years": 50},
    "NCT00000107": {"min_age_years": 54, "max_age_years": 54},
    "NCT00000108": {"min_age_years": None, "max_age_years": None},
    "NCT00000109": {"sex": "MALE"},
    "NCT00000110": {"sex": "M"},
    "NCT00000111": {"sex": "f"},
    "NCT00000112": {"sex": ""},
    "NCT00000113": {"sex": "MALE", "min_age_years": 70, "overall_status": "RECRUITING"},
}
MISSING_AGE_ID, MISSING_SEX_ID = "SYNTH-PT-901", "SYNTH-PT-902"

BREAST_TRIAL, LUNG_TRIAL, UNEMBEDDED_TRIAL = "NCT00000201", "NCT00000202", "NCT00000203"


async def _add_patient(
    session: AsyncSession, patient_id: str, *, like: str = "SYNTH-PT-001", **changes: Any
) -> None:
    """Store a copy of core patient `like` under `patient_id`, with `changes` applied."""
    data = core_patient(like).model_dump(mode="json") | {"patient_id": patient_id}
    await SyntheticPatientRepository(session).upsert_patient(
        SyntheticPatientUpsertInput.model_validate(data | changes)
    )


async def _seed_parity_catalog(session: AsyncSession) -> list[str]:
    """Every core patient plus one missing age and one missing sex, and the parity trials."""
    for item in load_core_scenarios().patients:
        await _add_patient(session, item.patient_id, like=item.patient_id)
    await _add_patient(session, MISSING_AGE_ID, age_years=None)
    await _add_patient(session, MISSING_SEX_ID, sex=None)
    studies = StudyRepository(session)
    for nct_id, overrides in PARITY_STUDIES.items():
        await studies.upsert_study(eligibility_study(nct_id, **({"sex": "ALL"} | overrides)), {})
    await session.commit()
    return [item.patient_id for item in load_core_scenarios().patients] + [
        MISSING_AGE_ID,
        MISSING_SEX_ID,
    ]


async def _seed_ranking_catalog(session: AsyncSession, transport: EmbeddingTransport) -> None:
    """SYNTH-PT-001 (HER2+ breast) and three all-comers trials: breast and lung are embedded,
    the third is not."""
    await _add_patient(session, "SYNTH-PT-001")
    studies = StudyRepository(session)
    embeddings = StudyCriteriaEmbeddingRepository(session)
    client = fake_embedding_client(transport)
    for nct_id, criteria, embedded in (
        (BREAST_TRIAL, "Inclusion Criteria:\n* HER2-positive breast cancer", True),
        (LUNG_TRIAL, "Inclusion Criteria:\n* NSCLC (lung)", True),
        (UNEMBEDDED_TRIAL, "Inclusion Criteria:\n* Prostate cancer", False),
    ):
        study, _ = await studies.upsert_study(
            eligibility_study(nct_id, conditions=[], sex="ALL", eligibility_criteria_raw=criteria),
            {},
        )
        if embedded:
            text = trial_embedding_text(StudyEmbeddingSource.model_validate(study))
            [vector] = await client.embed_texts([text])
            await embeddings.upsert_embedding(
                study.id,
                embedding=vector,
                source_sha256=embedding_source_sha256(text),
                embedding_model=TEST_EMBEDDING_MODEL,
            )
    await session.commit()
    transport.requests.clear()


def _service(
    session: AsyncSession, transport: EmbeddingTransport | None = None
) -> CandidateTrialService:
    return CandidateTrialService(
        SyntheticPatientRepository(session),
        StudyRepository(session),
        fake_embedding_client(transport) if transport is not None else None,
    )


def _hard_rule_admits(study: dict[str, Any], patient: PatientClinicalContext) -> bool:
    record = StudyEvaluationRecord.model_validate(
        eligibility_study("NCT00000000", **study).model_dump()
    )
    return not evaluate_prefilter(record, patient).exclusion_reasons


# --- [Safety] The hard-rule step only ever removes what the rules exclude ----------------------


async def test_sql_prefilter_never_excludes_a_pair_the_domain_rules_pass(
    db_session: AsyncSession,
) -> None:
    patient_ids = await _seed_parity_catalog(db_session)
    patients = SyntheticPatientRepository(db_session)
    studies = StudyRepository(db_session)
    service = _service(db_session)
    sql_removed_something = False

    for patient_id in patient_ids:
        patient = await patients.get_by_patient_id(patient_id)
        context = PatientClinicalContext.model_validate(patient)
        admitted = {
            nct_id
            for nct_id, overrides in PARITY_STUDIES.items()
            if _hard_rule_admits({"sex": "ALL"} | overrides, context)
        }
        sql_kept = {
            record.nct_id
            for record in await studies.find_retrieval_candidates(
                recruiting_status=RECRUITING_STATUS,
                patient_age=context.age_years,
                query_embedding=None,
            )
        }
        listed = await service.list_candidate_trials(patient_id, limit=100)

        assert admitted <= sql_kept, f"SQL step dropped admitted trials for {patient_id}"
        assert {item.nct_id for item in listed.items} == admitted
        assert listed.total == len(admitted)
        sql_removed_something |= len(sql_kept) < len(PARITY_STUDIES)

    assert sql_removed_something, "the SQL step should still be a speed-up"


async def test_missing_age_or_sex_keeps_restricted_trials_and_reports_the_gap(
    db_session: AsyncSession,
) -> None:
    await _seed_parity_catalog(db_session)

    no_age = await _service(db_session).list_candidate_trials(MISSING_AGE_ID, limit=100)
    no_sex = await _service(db_session).list_candidate_trials(MISSING_SEX_ID, limit=100)

    by_id = {item.nct_id: item for item in no_age.items}
    assert by_id["NCT00000106"].missing_demographics == [MissingDemographic.AGE]
    assert by_id["NCT00000105"].missing_demographics == [MissingDemographic.AGE]
    by_id = {item.nct_id: item for item in no_sex.items}
    assert by_id["NCT00000109"].missing_demographics == [MissingDemographic.SEX]


# --- [Safety] Ranking orders, never hides ------------------------------------------------------


async def test_unembedded_trials_are_returned_unranked_after_ranked_ones(
    db_session: AsyncSession,
) -> None:
    transport = EmbeddingTransport()
    await _seed_ranking_catalog(db_session, transport)

    page = await _service(db_session, transport).list_candidate_trials("SYNTH-PT-001")

    assert [(i.nct_id, i.is_ranked) for i in page.items] == [
        (BREAST_TRIAL, True),
        (LUNG_TRIAL, True),
        (UNEMBEDDED_TRIAL, False),
    ]
    assert page.items[0].similarity is not None
    assert page.items[0].similarity > (page.items[1].similarity or 0)
    assert (page.ranking_applied, page.ranked_total, page.total) == (True, 2, 3)


async def test_candidate_total_counts_every_trial_that_passed_the_hard_rules(
    db_session: AsyncSession,
) -> None:
    transport = EmbeddingTransport()
    await _seed_ranking_catalog(db_session, transport)
    service = _service(db_session, transport)

    first = await service.list_candidate_trials("SYNTH-PT-001", limit=1)
    rest = await service.list_candidate_trials("SYNTH-PT-001", limit=5, offset=1)

    assert (first.total, rest.total) == (3, 3)
    assert [i.nct_id for i in first.items + rest.items] == [
        BREAST_TRIAL,
        LUNG_TRIAL,
        UNEMBEDDED_TRIAL,
    ]


async def test_query_embedding_failure_returns_every_candidate_unranked(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="app.services.candidate_trial_service")
    transport = EmbeddingTransport()
    await _seed_ranking_catalog(db_session, transport)
    transport.fail_next(openai_error_response(500, "server_error", "down"))

    page = await _service(db_session, transport).list_candidate_trials("SYNTH-PT-001")

    assert (page.ranking_applied, page.ranked_total, page.total) == (False, 0, 3)
    assert not any(item.is_ranked for item in page.items)
    [warning] = [r for r in caplog.records if r.message == "candidate_trials.ranking_skipped"]
    assert warning.__dict__["candidate_trials_error_code"] == "OPENAI_UNAVAILABLE"


async def test_without_openai_configured_candidates_are_listed_unranked(
    db_session: AsyncSession,
) -> None:
    await _seed_ranking_catalog(db_session, EmbeddingTransport())

    page = await _service(db_session).list_candidate_trials("SYNTH-PT-001")

    assert (page.ranking_applied, page.total) == (False, 3)


# --- [Privacy] Only clinical facts reach the provider ------------------------------------------


async def test_query_sent_to_the_provider_has_no_location_or_identifier(
    db_session: AsyncSession,
) -> None:
    transport = EmbeddingTransport()
    await _seed_ranking_catalog(db_session, transport)
    item = core_patient("SYNTH-PT-001")

    await _service(db_session, transport).list_candidate_trials("SYNTH-PT-001")

    [request] = transport.requests
    body = request.content.decode()
    assert "HER2" in body
    # Distinctive values only: a two-letter state code is a substring of ordinary words.
    for withheld in (item.patient_id, item.city, item.zip_code, str(item.latitude)):
        assert withheld is not None
        assert withheld not in body


# --- Edges ------------------------------------------------------------------------------------


async def test_unknown_patient_is_not_found(db_session: AsyncSession) -> None:
    with pytest.raises(ResourceNotFoundError):
        await _service(db_session).list_candidate_trials("SYNTH-PT-999")


async def test_listing_log_carries_counts_only(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.services.candidate_trial_service")
    transport = EmbeddingTransport()
    await _seed_ranking_catalog(db_session, transport)

    await _service(db_session, transport).list_candidate_trials("SYNTH-PT-001")

    [record] = [r for r in caplog.records if r.message == "candidate_trials.listed"]
    payload = json.dumps(record.__dict__, default=str)
    assert record.__dict__["candidate_trials_total"] == 3
    assert record.__dict__["candidate_trials_ranked"] == 2
    assert "HER2" not in payload
