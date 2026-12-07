"""EligibilityService (US-2.4) against real Postgres and a scripted OpenAI transport.

Each test runs in the conftest per-test transaction; `commit()` only releases a savepoint.
"""

import json
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients import LLMClinicalReasoner
from app.core.exceptions import ExternalIntegrationError, ResourceNotFoundError
from app.core.logging import StructuredJsonFormatter
from app.domain.eligibility_verdict import (
    CRITERIA_UNAVAILABLE_REASON,
    MISSING_DEMOGRAPHICS_REASON,
)
from app.domain.input_fingerprint import criteria_text_sha256, record_sha256
from app.models import AuditLog, TrialMatch
from app.repositories import (
    AuditLogRepository,
    FacilityRepository,
    StudyCriteriaEmbeddingRepository,
    StudyRepository,
    SyntheticPatientRepository,
    TrialMatchRepository,
    verify_entry,
)
from app.schemas import (
    ActorContext,
    ClauseStatus,
    ClauseType,
    EligibilityEvaluateRequest,
    EligibilityStatus,
    MissingDemographic,
    PatientClinicalContext,
    PreFilterExclusionReason,
    ReviewStatus,
    StudyEvaluationRecord,
    StudyIngestRequest,
    SyntheticPatientUpsertInput,
    TrialMatchRead,
)
from app.schemas.eligibility import CRITERIA_UNAVAILABLE_FLAG, ConditionAnswer
from app.services import EligibilityService, StudyService, SyntheticPatientService
from evals.audit_tampering import tamper_with_snapshot
from evals.ctgov_fakes import (
    ScriptedTransport,
    SleepSpy,
    ctgov_page,
    ctgov_study,
    fake_ctgov_client,
)
from evals.helpers import (
    FEMALE_STUDY_NCT_ID,
    SYNTHETIC_CRITERIA,
    core_patient,
    count_rows,
    eligibility_study,
    load_core_scenarios,
    seed_eligibility_fixtures,
)
from evals.openai_fakes import (
    ELIGIBLE_PAYLOAD,
    LVEF_FLAG,
    MISSING_LVEF_PAYLOAD,
    TEST_MODEL,
    chat_completion_response,
    fake_reasoner,
    openai_error_response,
)

COORDINATOR = ActorContext(actor_id="coordinator-7", actor_role="COORDINATOR")
NO_CRITERIA_NCT_ID = "NCT09990009"


def _service(session: AsyncSession, reasoner: LLMClinicalReasoner | None) -> EligibilityService:
    return EligibilityService(
        SyntheticPatientRepository(session),
        StudyRepository(session),
        TrialMatchRepository(session),
        AuditLogRepository(session),
        reasoner,
    )


def _request(patient_id: str, *, force_llm: bool = False) -> EligibilityEvaluateRequest:
    return EligibilityEvaluateRequest(
        patient_id=patient_id, nct_id=FEMALE_STUDY_NCT_ID, force_llm=force_llm
    )


async def _audit_entries(session: AsyncSession) -> list[AuditLog]:
    # Unordered on purpose: these tests assert on the set of entries, not their sequence.
    return list(await session.scalars(select(AuditLog)))


# --- Pre-filter gate --------------------------------------------------------------------------


async def test_prefilter_failure_skips_llm_and_audits_deterministic_ineligible(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport()

    result = await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-006"), COORDINATOR
    )

    assert transport.requests == []
    assert result.overall_status is EligibilityStatus.INELIGIBLE
    assert result.prefilter_passed is False
    assert result.prefilter_exclusion_reasons == [PreFilterExclusionReason.SEX_MISMATCH]
    assert (result.model_reported_confidence, result.clause_evaluations, result.llm_model) == (
        None,
        [],
        None,
    )
    assert "SEX_MISMATCH" in result.summary_rationale
    (entry,) = await _audit_entries(db_session)
    assert (entry.entity_type, entry.entity_id, entry.action) == (
        "trial_match",
        f"SYNTH-PT-006:{FEMALE_STUDY_NCT_ID}",
        "MATCH_EVALUATED",
    )
    assert (entry.actor_id, entry.actor_role) == ("coordinator-7", "COORDINATOR")
    assert entry.payload_snapshot == result.model_dump(mode="json")
    assert verify_entry(entry)


async def test_prefilter_only_evaluation_needs_no_openai_configuration(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)

    result = await _service(db_session, reasoner=None).evaluate_pair(
        _request("SYNTH-PT-006"), COORDINATOR
    )

    assert result.overall_status is EligibilityStatus.INELIGIBLE


async def test_force_llm_runs_reasoning_but_holds_the_prefilter_exclusion(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    result = await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-006", force_llm=True), COORDINATOR
    )

    assert len(transport.requests) == 1
    assert result.overall_status is EligibilityStatus.INELIGIBLE  # the LLM said ELIGIBLE
    assert (result.force_llm, result.llm_model, result.prefilter_passed) == (
        True,
        TEST_MODEL,
        False,
    )
    assert len(result.clause_evaluations) == 4
    assert result.summary_rationale.startswith("Held INELIGIBLE by the deterministic pre-filter")
    (entry,) = await _audit_entries(db_session)
    assert entry.reason_for_change is not None and "forced" in entry.reason_for_change


# --- Missing data: never a false negative, never a false positive -----------------------------


async def _seed_patient(
    session: AsyncSession,
    patient_id: str,
    *,
    repository: SyntheticPatientRepository | None = None,
    **overrides: Any,
) -> None:
    """A variant of core patient SYNTH-PT-001 (54, female, HER2+), committed as arrangement."""
    fields = (
        core_patient("SYNTH-PT-001").model_dump(mode="json")
        | {"patient_id": patient_id}
        | overrides
    )
    await (repository or SyntheticPatientRepository(session)).upsert_patient(
        SyntheticPatientUpsertInput.model_validate(fields)
    )
    await session.commit()


AGE_FLAG = MissingDemographic.AGE.flag


async def test_missing_demographics_skip_llm_and_store_potentially_eligible_with_flag(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    await _seed_patient(db_session, "SYNTH-PT-901", age_years=None)
    transport = ScriptedTransport()

    result = await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-901"), COORDINATOR
    )

    assert transport.requests == []
    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert result.missing_information_flags == [AGE_FLAG]
    assert (result.prefilter_passed, result.prefilter_exclusion_reasons) == (False, [])
    assert (result.model_reported_confidence, result.llm_model) == (None, None)
    (entry,) = await _audit_entries(db_session)
    assert entry.reason_for_change == MISSING_DEMOGRAPHICS_REASON


async def test_force_llm_with_missing_demographics_caps_an_llm_eligible(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    await _seed_patient(db_session, "SYNTH-PT-901", age_years=None)
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    result = await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-901", force_llm=True), COORDINATOR
    )

    assert len(transport.requests) == 1
    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE  # the LLM said ELIGIBLE
    assert result.missing_information_flags == [AGE_FLAG]
    assert result.model_reported_confidence == ELIGIBLE_PAYLOAD["model_reported_confidence"]


async def test_force_llm_with_exclusion_and_missing_data_stays_ineligible(
    db_session: AsyncSession,
) -> None:
    # Flagging missing data re-validates the assessment; the hard-rule hold must still win.
    await seed_eligibility_fixtures(db_session)
    await _seed_patient(db_session, "SYNTH-PT-902", age_years=None, sex="MALE")
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    result = await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-902", force_llm=True), COORDINATOR
    )

    assert result.overall_status is EligibilityStatus.INELIGIBLE
    assert result.prefilter_exclusion_reasons == [PreFilterExclusionReason.SEX_MISMATCH]
    assert result.missing_information_flags == [AGE_FLAG]


@pytest.mark.parametrize("force_llm", [False, True])
async def test_trial_without_criteria_text_skips_llm_and_is_never_eligible(
    db_session: AsyncSession, force_llm: bool
) -> None:
    await seed_eligibility_fixtures(db_session)
    await StudyRepository(db_session).upsert_study(
        eligibility_study(NO_CRITERIA_NCT_ID, eligibility_criteria_raw="  "), facilities_by_key={}
    )
    await db_session.commit()

    # No reasoner at all: the evaluation must not even need one.
    result = await _service(db_session, reasoner=None).evaluate_pair(
        EligibilityEvaluateRequest(
            patient_id="SYNTH-PT-001", nct_id=NO_CRITERIA_NCT_ID, force_llm=force_llm
        ),
        COORDINATOR,
    )

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert result.missing_information_flags == [CRITERIA_UNAVAILABLE_FLAG]
    assert (result.prefilter_passed, result.llm_model) == (True, None)
    (entry,) = await _audit_entries(db_session)
    assert entry.reason_for_change == CRITERIA_UNAVAILABLE_REASON


# --- Freshness and review state ---------------------------------------------------------------


async def test_fresh_match_is_current_and_pending_review(db_session: AsyncSession) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    result = await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-001"), COORDINATOR
    )

    assert (result.is_stale, result.review_status) == (False, ReviewStatus.PENDING_REVIEW)
    (entry,) = await _audit_entries(db_session)
    assert (entry.payload_snapshot["is_stale"], entry.payload_snapshot["review_status"]) == (
        False,
        "PENDING_REVIEW",
    )
    assert not {"study_last_synced_at", "patient_updated_at"} & entry.payload_snapshot.keys()


@pytest.mark.parametrize("changed", ["patient", "study"])
async def test_match_turns_stale_when_its_inputs_change_after_evaluation(
    db_session: AsyncSession, changed: str
) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))
    service = _service(db_session, fake_reasoner(transport))
    evaluated = await service.evaluate_pair(_request("SYNTH-PT-001"), COORDINATOR)
    await db_session.commit()

    def later() -> datetime:
        return evaluated.evaluated_at + timedelta(minutes=1)

    if changed == "patient":
        await _seed_patient(
            db_session,
            "SYNTH-PT-001",
            repository=SyntheticPatientRepository(db_session, clock=later),
        )
    else:
        await StudyRepository(db_session, clock=later).upsert_study(
            eligibility_study(FEMALE_STUDY_NCT_ID), facilities_by_key={}
        )
    page = await service.list_matches(patient_id="SYNTH-PT-001")

    (item,) = page.items
    assert item.is_stale is True


# --- LLM reasoning ----------------------------------------------------------------------------


async def test_clear_match_persists_eligible_with_clause_citations(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    result = await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-001"), COORDINATOR
    )

    assert result.overall_status is EligibilityStatus.ELIGIBLE
    stored = await db_session.scalar(select(TrialMatch).execution_options(populate_existing=True))
    assert stored is not None
    # Stored as scripted, plus the model's own answer the status was derived from: YES for the
    # met inclusion criteria, NO for the absent exclusion (E1, active CNS metastases).
    answers = ["YES", "YES", "YES", "NO"]
    assert stored.clause_evaluations == [
        clause | {"patient_meets_condition": answer}
        for clause, answer in zip(ELIGIBLE_PAYLOAD["clause_evaluations"], answers, strict=True)
    ]
    assert stored.llm_model == TEST_MODEL
    assert stored.reasoning_version == "2"


async def test_stored_criteria_are_numbered_for_the_reasoner(db_session: AsyncSession) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-001"), COORDINATOR
    )

    (request,) = transport.requests
    trial = json.loads(json.loads(request.content)["messages"][1]["content"])["trial"]
    assert [(c["criterion_id"], c["text"]) for c in trial["criteria"]] == [
        ("I1", "HER2-positive breast cancer"),
        ("I2", "ECOG 0-1"),
        ("I3", "LVEF >= 50%"),
        ("E1", "Active CNS metastases"),
    ]


async def test_missing_lvef_persists_potentially_eligible_with_flags(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(chat_completion_response(MISSING_LVEF_PAYLOAD))

    result = await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-002"), COORDINATOR
    )

    assert result.overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE
    assert result.missing_information_flags == [LVEF_FLAG]
    (entry,) = await _audit_entries(db_session)
    assert entry.payload_snapshot["overall_status"] == "POTENTIALLY_ELIGIBLE"
    assert entry.payload_snapshot["missing_information_flags"] == [LVEF_FLAG]


async def test_reevaluation_updates_the_pair_and_appends_a_second_audit_entry(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(
        chat_completion_response(ELIGIBLE_PAYLOAD),
        chat_completion_response(MISSING_LVEF_PAYLOAD),
    )
    service = _service(db_session, fake_reasoner(transport))

    first = await service.evaluate_pair(_request("SYNTH-PT-001"), COORDINATOR)
    await db_session.commit()
    second = await service.evaluate_pair(_request("SYNTH-PT-001"), COORDINATOR)

    assert second.id == first.id
    assert (first.overall_status, second.overall_status) == (
        EligibilityStatus.ELIGIBLE,
        EligibilityStatus.POTENTIALLY_ELIGIBLE,
    )
    assert second.updated_at > first.updated_at
    assert await count_rows(db_session, TrialMatch) == 1
    statuses = [e.payload_snapshot["overall_status"] for e in await _audit_entries(db_session)]
    assert sorted(statuses) == ["ELIGIBLE", "POTENTIALLY_ELIGIBLE"]


async def test_evaluation_log_carries_ids_and_verdict_only(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.services.eligibility_service")
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(chat_completion_response(MISSING_LVEF_PAYLOAD))

    await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-002"), COORDINATOR
    )

    (record,) = [r for r in caplog.records if r.message == "eligibility.evaluated"]
    expected = {
        "patient_id": "SYNTH-PT-002",
        "nct_id": FEMALE_STUDY_NCT_ID,
        "prefilter_passed": True,
        "eligibility_llm_invoked": True,
        "eligibility_overall_status": "POTENTIALLY_ELIGIBLE",
        "trial_match_created": True,
    }
    assert {key: vars(record).get(key) for key in expected} == expected
    assert LVEF_FLAG not in StructuredJsonFormatter().format(record)


# --- Failures ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("patient_id", "nct_id"),
    [("SYNTH-PT-999", FEMALE_STUDY_NCT_ID), ("SYNTH-PT-001", "NCT09999999")],
    ids=["unknown-patient", "unknown-study"],
)
async def test_unknown_patient_or_study_is_not_found(
    db_session: AsyncSession, patient_id: str, nct_id: str
) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport()

    with pytest.raises(ResourceNotFoundError):
        await _service(db_session, fake_reasoner(transport)).evaluate_pair(
            EligibilityEvaluateRequest(patient_id=patient_id, nct_id=nct_id), COORDINATOR
        )

    assert transport.requests == []


async def test_upstream_failure_writes_no_match_and_no_audit_entry(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(openai_error_response(500, "server_error", "boom"))

    with pytest.raises(ExternalIntegrationError) as caught:
        await _service(db_session, fake_reasoner(transport)).evaluate_pair(
            _request("SYNTH-PT-001"), COORDINATOR
        )

    assert caught.value.error_code == "OPENAI_UNAVAILABLE"
    assert await count_rows(db_session, TrialMatch) == 0
    assert await count_rows(db_session, AuditLog) == 0


async def test_llm_evaluation_without_openai_configuration_is_unavailable(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)

    with pytest.raises(ExternalIntegrationError) as caught:
        await _service(db_session, reasoner=None).evaluate_pair(
            _request("SYNTH-PT-001"), COORDINATOR
        )

    assert caught.value.error_code == "OPENAI_UNAVAILABLE"
    assert "not configured" in caught.value.message


# --- Evaluated criteria are frozen with the match ---------------------------------------------

UNNUMBERED_NCT_ID = "NCT09990004"
PARAGRAPH_CRITERIA = "Adults with HER2-positive disease and adequate cardiac function may enrol."


async def _stored_match(session: AsyncSession) -> TrialMatch:
    stored = await session.scalar(select(TrialMatch).execution_options(populate_existing=True))
    assert stored is not None
    return stored


async def test_llm_evaluation_freezes_the_numbered_criteria_and_text_digest(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    result = await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-001"), COORDINATOR
    )

    expected = [
        {"criterion_id": "I1", "clause_type": "INCLUSION", "text": "HER2-positive breast cancer"},
        {"criterion_id": "I2", "clause_type": "INCLUSION", "text": "ECOG 0-1"},
        {"criterion_id": "I3", "clause_type": "INCLUSION", "text": "LVEF >= 50%"},
        {"criterion_id": "E1", "clause_type": "EXCLUSION", "text": "Active CNS metastases"},
    ]
    stored = await _stored_match(db_session)
    assert stored.evaluated_criteria == expected
    assert stored.evaluated_criteria_raw is None  # numbered, so the list is the record
    assert stored.evaluated_criteria_sha256 == criteria_text_sha256(SYNTHETIC_CRITERIA)
    # Part of the response, and so of the tamper-evident audit snapshot.
    assert [c.model_dump(mode="json") for c in result.evaluated_criteria] == expected
    (entry,) = await _audit_entries(db_session)
    assert entry.payload_snapshot["evaluated_criteria"] == expected
    assert entry.payload_snapshot["evaluated_criteria_sha256"] == stored.evaluated_criteria_sha256


async def test_unnumbered_criteria_are_frozen_as_the_raw_text_sent(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    await StudyRepository(db_session).upsert_study(
        eligibility_study(UNNUMBERED_NCT_ID, eligibility_criteria_raw=PARAGRAPH_CRITERIA),
        facilities_by_key={},
    )
    await db_session.commit()
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))

    await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        EligibilityEvaluateRequest(patient_id="SYNTH-PT-001", nct_id=UNNUMBERED_NCT_ID),
        COORDINATOR,
    )

    stored = await _stored_match(db_session)
    assert stored.evaluated_criteria == []
    assert stored.evaluated_criteria_raw == PARAGRAPH_CRITERIA
    assert stored.evaluated_criteria_sha256 == criteria_text_sha256(PARAGRAPH_CRITERIA)


async def test_prefilter_only_evaluation_records_no_evaluated_criteria(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)

    result = await _service(db_session, reasoner=None).evaluate_pair(
        _request("SYNTH-PT-006"), COORDINATOR
    )

    stored = await _stored_match(db_session)
    assert (stored.evaluated_criteria, stored.evaluated_criteria_raw) == ([], None)
    assert stored.evaluated_criteria_sha256 is None
    assert result.evaluated_criteria == []


async def test_reingested_criteria_leave_the_stored_record_intact(
    db_session: AsyncSession,
) -> None:
    # The motivating case: re-ingestion overwrites the study's text and renumbers it.
    await seed_eligibility_fixtures(db_session)
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))
    await _service(db_session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-001"), COORDINATOR
    )
    await db_session.commit()
    revised = "Inclusion Criteria:\n* Age 18-70\n* HER2-positive breast cancer\n"

    await StudyRepository(db_session).upsert_study(
        eligibility_study(FEMALE_STUDY_NCT_ID, eligibility_criteria_raw=revised),
        facilities_by_key={},
    )
    await db_session.commit()

    stored = await _stored_match(db_session)
    assert stored.evaluated_criteria[0] == {
        "criterion_id": "I1",
        "clause_type": "INCLUSION",
        "text": "HER2-positive breast cancer",  # what I1 meant when it was evaluated
    }
    assert stored.evaluated_criteria_sha256 == criteria_text_sha256(SYNTHETIC_CRITERIA)
    assert stored.evaluated_criteria_sha256 != criteria_text_sha256(revised)


# --- Patient chart referenced from the audit ledger -------------------------------------------


def _ctgov_female_study(**protocol_changes: str) -> dict[str, Any]:
    """The female-only fixture study as ClinicalTrials.gov would return it."""
    study = ctgov_study(FEMALE_STUDY_NCT_ID, eligibilityCriteria=SYNTHETIC_CRITERIA)
    study["protocolSection"]["statusModule"].update(protocol_changes)
    return study


async def _ingest_audited(session: AsyncSession, study: dict[str, Any]) -> None:
    transport = ScriptedTransport(ctgov_page(study))
    await StudyService(
        fake_ctgov_client(transport, SleepSpy()),
        StudyRepository(session),
        FacilityRepository(session),
        AuditLogRepository(session),
        StudyCriteriaEmbeddingRepository(session),
        None,
    ).ingest_studies(
        StudyIngestRequest(), ActorContext(actor_id="system", actor_role="INGESTION_SERVICE")
    )
    await session.commit()


async def _seed_audited(session: AsyncSession) -> None:
    """Fixtures, then the core charts and the female-only study written the production way
    (audited seed and ingestion), so the ledger holds the versions evaluations reference."""
    await seed_eligibility_fixtures(session)
    await SyntheticPatientService(
        SyntheticPatientRepository(session), AuditLogRepository(session)
    ).seed(load_core_scenarios(), COORDINATOR)
    await session.commit()
    await _ingest_audited(session, _ctgov_female_study())


async def _latest_chart_entry(session: AsyncSession, patient_id: str) -> AuditLog:
    entry = await AuditLogRepository(session).latest_event(
        entity_type="synthetic_patient", entity_id=patient_id, action="PATIENT_SEEDED"
    )
    assert entry is not None
    return entry


async def _evaluate_pt001(session: AsyncSession) -> TrialMatchRead:
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))
    return await _service(session, fake_reasoner(transport)).evaluate_pair(
        _request("SYNTH-PT-001"), COORDINATOR
    )


async def test_llm_evaluation_references_the_audited_chart_version(
    db_session: AsyncSession,
) -> None:
    await _seed_audited(db_session)
    chart_entry = await _latest_chart_entry(db_session, "SYNTH-PT-001")

    result = await _evaluate_pt001(db_session)

    patient = await SyntheticPatientRepository(db_session).get_by_patient_id("SYNTH-PT-001")
    sent = PatientClinicalContext.model_validate(patient)
    assert result.evaluated_patient_audit_entry_id == chart_entry.id
    assert result.evaluated_patient_sha256 == record_sha256(sent)
    # The evaluation's own audit entry binds the verdict to that chart version by reference;
    # the chart itself is not copied into it.
    (match_entry,) = [e for e in await _audit_entries(db_session) if e.action == "MATCH_EVALUATED"]
    assert match_entry.payload_snapshot["evaluated_patient_audit_entry_id"] == str(chart_entry.id)
    assert "lab_results" not in json.dumps(match_entry.payload_snapshot)


async def test_detail_shows_the_chart_as_evaluated_after_a_reseed(
    db_session: AsyncSession,
) -> None:
    await _seed_audited(db_session)
    result = await _evaluate_pt001(db_session)
    await db_session.commit()
    reseed = load_core_scenarios()
    pt001 = reseed.patients[0]
    assert pt001.patient_id == "SYNTH-PT-001"
    reseed.patients = [pt001.model_copy(update={"medications": ["new-synthetic-drug"]})]
    await SyntheticPatientService(
        SyntheticPatientRepository(db_session), AuditLogRepository(db_session)
    ).seed(reseed, COORDINATOR)
    await db_session.commit()

    detail = await _service(db_session, reasoner=None).get_match(result.id)

    assert detail.evaluated_patient_chart is not None
    assert "new-synthetic-drug" not in detail.evaluated_patient_chart.medications
    assert detail.evaluated_patient_chart.medications == pt001.medications
    assert detail.evaluated_patient_chart_verified is True
    assert detail.patient_chart_changed_since_evaluation is True
    assert detail.criteria_changed_since_evaluation is False


async def test_detail_marks_a_tampered_chart_entry_as_unverified(
    db_session: AsyncSession,
) -> None:
    await _seed_audited(db_session)
    result = await _evaluate_pt001(db_session)
    await db_session.commit()
    assert result.evaluated_patient_audit_entry_id is not None

    await tamper_with_snapshot(db_session, result.evaluated_patient_audit_entry_id)
    detail = await _service(db_session, reasoner=None).get_match(result.id)

    assert detail.evaluated_patient_chart_verified is False


async def test_unaudited_chart_is_fingerprinted_but_left_unreferenced(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    # seed_eligibility_fixtures writes charts without the audit, as no production path may.
    caplog.set_level(logging.WARNING, logger="app.services.match_evaluation_service")
    await seed_eligibility_fixtures(db_session)

    result = await _evaluate_pt001(db_session)
    detail = await _service(db_session, reasoner=None).get_match(result.id)

    assert result.evaluated_patient_audit_entry_id is None
    assert result.evaluated_patient_sha256 is not None
    assert (detail.evaluated_patient_chart, detail.evaluated_patient_chart_verified) == (
        None,
        False,
    )
    assert detail.patient_chart_changed_since_evaluation is False
    assert any(r.message == "eligibility.input_version_unreferenced" for r in caplog.records)


async def test_hard_rule_only_evaluation_still_references_its_inputs(
    db_session: AsyncSession,
) -> None:
    # SEX_MISMATCH depends on the chart's sex and the trial's sex limit: both must be traceable.
    await _seed_audited(db_session)
    result = await _service(db_session, reasoner=None).evaluate_pair(
        _request("SYNTH-PT-006"), COORDINATOR
    )

    detail = await _service(db_session, reasoner=None).get_match(result.id)

    assert detail.evaluated_patient_chart is not None
    assert detail.evaluated_patient_chart.sex == "MALE"
    assert detail.evaluated_study is not None
    assert detail.evaluated_study.sex == "FEMALE"
    assert (detail.evaluated_patient_chart_verified, detail.evaluated_study_verified) == (
        True,
        True,
    )
    assert detail.criteria_changed_since_evaluation is None  # no criteria were evaluated


# --- Trial version referenced from the audit ledger -------------------------------------------


async def test_evaluation_references_the_audited_trial_version(db_session: AsyncSession) -> None:
    await _seed_audited(db_session)
    study_entry = await AuditLogRepository(db_session).latest_event(
        entity_type="Study", entity_id=FEMALE_STUDY_NCT_ID, action="STUDY_INGESTED"
    )
    assert study_entry is not None

    result = await _evaluate_pt001(db_session)

    study = await StudyRepository(db_session).get_by_nct_id(FEMALE_STUDY_NCT_ID)
    assert result.evaluated_study_audit_entry_id == study_entry.id
    assert result.evaluated_study_sha256 == record_sha256(
        StudyEvaluationRecord.model_validate(study)
    )


async def test_detail_shows_the_trial_as_evaluated_after_a_reingest(
    db_session: AsyncSession,
) -> None:
    await _seed_audited(db_session)
    result = await _evaluate_pt001(db_session)
    await db_session.commit()

    await _ingest_audited(db_session, _ctgov_female_study(overallStatus="ACTIVE_NOT_RECRUITING"))
    detail = await _service(db_session, reasoner=None).get_match(result.id)

    assert detail.evaluated_study is not None
    assert detail.evaluated_study.overall_status == "RECRUITING"  # as it was when evaluated
    assert detail.evaluated_study_verified is True
    assert detail.study_changed_since_evaluation is True
    assert detail.criteria_changed_since_evaluation is False  # only the status changed


async def test_detail_marks_a_tampered_trial_entry_as_unverified(
    db_session: AsyncSession,
) -> None:
    await _seed_audited(db_session)
    result = await _evaluate_pt001(db_session)
    await db_session.commit()
    assert result.evaluated_study_audit_entry_id is not None

    await tamper_with_snapshot(db_session, result.evaluated_study_audit_entry_id)
    detail = await _service(db_session, reasoner=None).get_match(result.id)

    assert detail.evaluated_study_verified is False
    assert detail.evaluated_patient_chart_verified is True  # only the trial entry was altered


async def test_unaudited_trial_is_fingerprinted_but_left_unreferenced(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    # seed_eligibility_fixtures writes the study without the audit, as no production path may.
    caplog.set_level(logging.WARNING, logger="app.services.match_evaluation_service")
    await seed_eligibility_fixtures(db_session)

    result = await _evaluate_pt001(db_session)

    assert result.evaluated_study_audit_entry_id is None
    assert result.evaluated_study_sha256 is not None
    assert any(
        r.message == "eligibility.input_version_unreferenced"
        and getattr(r, "reference_entity_type", None) == "Study"
        for r in caplog.records
    )


async def test_unknown_match_is_not_found(db_session: AsyncSession) -> None:
    with pytest.raises(ResourceNotFoundError):
        await _service(db_session, reasoner=None).get_match(uuid.uuid4())


# --- Reasoning contract: the model's answer is kept beside the derived status ------------------


async def test_stored_clause_keeps_the_models_answer_beside_the_derived_status(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    result = await _evaluate_pt001(db_session)

    assert result.reasoning_version == "2"
    assert [
        (c.clause_type, c.patient_meets_condition, c.status) for c in result.clause_evaluations
    ] == [
        (ClauseType.INCLUSION, ConditionAnswer.YES, ClauseStatus.SATISFIED),
        (ClauseType.INCLUSION, ConditionAnswer.YES, ClauseStatus.SATISFIED),
        (ClauseType.INCLUSION, ConditionAnswer.YES, ClauseStatus.SATISFIED),
        (ClauseType.EXCLUSION, ConditionAnswer.NO, ClauseStatus.SATISFIED),
    ]
    (entry,) = await _audit_entries(db_session)
    assert entry.payload_snapshot["reasoning_version"] == "2"
    assert entry.payload_snapshot["clause_evaluations"][3]["patient_meets_condition"] == "NO"


async def test_hard_rule_only_evaluation_records_no_reasoning_version(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)

    result = await _service(db_session, reasoner=None).evaluate_pair(
        _request("SYNTH-PT-006"), COORDINATOR
    )

    assert (result.llm_model, result.reasoning_version) == (None, None)


async def test_matches_stored_before_the_change_read_back_unchanged(
    db_session: AsyncSession,
) -> None:
    await seed_eligibility_fixtures(db_session)
    result = await _evaluate_pt001(db_session)
    # A match as stored before the model answered facts: the clause has only a status, and no
    # reasoning version is recorded.
    legacy_clause = {
        "criterion_id": "E1",
        "clause_type": "EXCLUSION",
        "criterion_text": "Active CNS metastases",
        "status": "VIOLATED",
        "patient_evidence": "imaging: brain MRI with metastases",
    }
    stored = await db_session.scalar(select(TrialMatch))
    assert stored is not None
    stored.clause_evaluations = [legacy_clause]
    stored.reasoning_version = None
    await db_session.commit()

    detail = await _service(db_session, reasoner=None).get_match(result.id)

    (clause,) = detail.clause_evaluations
    assert clause.status is ClauseStatus.VIOLATED  # read exactly as evaluated and audited
    assert clause.patient_meets_condition is None
    assert detail.reasoning_version is None
