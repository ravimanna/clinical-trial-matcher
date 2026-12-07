"""CohortScreeningService (US-3.3) against real Postgres and fake OpenAI transports.

All patients are synthetic. Each test runs in the conftest per-test transaction; `commit()` only
releases a savepoint. The female-only study from `seed_eligibility_fixtures` admits the six
female core patients (001, 002, 004, 007, 008, 010) and excludes the four male ones on sex.
"""

import json
import logging
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients import EmbeddingClient, LLMClinicalReasoner
from app.core.exceptions import ResourceNotFoundError
from app.models import AuditLog, Study, SyntheticPatient, TrialMatch
from app.repositories import (
    AuditLogRepository,
    FacilityRepository,
    StudyCriteriaEmbeddingRepository,
    StudyRepository,
    SyntheticPatientRepository,
    TrialMatchRepository,
    ZipCentroidRepository,
    verify_entry,
)
from app.schemas import (
    ActorContext,
    EligibilityEvaluateRequest,
    EligibilityStatus,
    MissingDemographic,
    PreFilterExclusionReason,
    SyntheticPatientUpsertInput,
)
from app.schemas.cohort_screening import (
    CandidateSource,
    CohortScreeningRead,
    CohortScreeningRequest,
    NearestSiteStatus,
)
from app.services import CohortScreeningService, EligibilityService
from evals.helpers import (
    FEMALE_STUDY_NCT_ID,
    core_patient,
    count_rows,
    eligibility_study,
    facility_location,
    seed_eligibility_fixtures,
)
from evals.openai_fakes import (
    ELIGIBLE_PAYLOAD,
    MISSING_LVEF_PAYLOAD,
    TEST_EMBEDDING_MODEL,
    EmbeddingTransport,
    PatientKeyedChatTransport,
    chat_completion_response,
    fake_embedding_client,
    fake_reasoner,
    keyword_vector,
    openai_error_response,
)

RECRUITER = ActorContext(actor_id="recruiter-3", actor_role="RECRUITER")
FEMALE_CANDIDATES = [f"SYNTH-PT-0{n:02d}" for n in (1, 2, 4, 7, 8, 10)]
MALE_PATIENTS = [f"SYNTH-PT-0{n:02d}" for n in (3, 5, 6, 9)]


def _service(
    session: AsyncSession,
    reasoner: LLMClinicalReasoner | None = None,
    embedder: EmbeddingClient | None = None,
    **options: Any,
) -> CohortScreeningService:
    return CohortScreeningService(
        StudyRepository(session),
        SyntheticPatientRepository(session),
        TrialMatchRepository(session),
        StudyCriteriaEmbeddingRepository(session),
        ZipCentroidRepository(session),
        AuditLogRepository(session),
        reasoner,
        embedder,
        **options,
    )


async def _screen(
    session: AsyncSession,
    transport: PatientKeyedChatTransport | None = None,
    *,
    nct_id: str = FEMALE_STUDY_NCT_ID,
    embedder: EmbeddingClient | None = None,
    **request: Any,
) -> CohortScreeningRead:
    reasoner = fake_reasoner(transport) if transport is not None else None
    result = await _service(session, reasoner, embedder).screen_cohort(
        CohortScreeningRequest(nct_id=nct_id, **request), RECRUITER
    )
    await session.commit()
    return result


async def _entries(session: AsyncSession, action: str) -> list[AuditLog]:
    return list(
        await session.scalars(
            select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.sequence)
        )
    )


async def _add_patient(session: AsyncSession, patient_id: str, **changes: Any) -> None:
    """A variant of core patient SYNTH-PT-001 (54, female, HER2+), committed as arrangement."""
    data = core_patient("SYNTH-PT-001").model_dump(mode="json") | {"patient_id": patient_id}
    await SyntheticPatientRepository(session).upsert_patient(
        SyntheticPatientUpsertInput.model_validate(data | changes)
    )
    await session.commit()


@pytest.fixture
async def seeded(db_session: AsyncSession) -> AsyncSession:
    await seed_eligibility_fixtures(db_session)
    return db_session


# --- One decision path --------------------------------------------------------------------------


async def test_cohort_verdict_equals_single_pair_verdict_for_the_same_inputs(
    seeded: AsyncSession,
) -> None:
    answers = {"SYNTH-PT-002": chat_completion_response(MISSING_LVEF_PAYLOAD)}
    await _add_patient(seeded, "SYNTH-PT-901", age_years=None)

    result = await _screen(seeded, PatientKeyedChatTransport(answers, default=ELIGIBLE_PAYLOAD))
    screened = {entry.entity_id: entry for entry in await _entries(seeded, "MATCH_EVALUATED")}
    single = EligibilityService(
        SyntheticPatientRepository(seeded),
        StudyRepository(seeded),
        TrialMatchRepository(seeded),
        AuditLogRepository(seeded),
        fake_reasoner(PatientKeyedChatTransport(answers, default=ELIGIBLE_PAYLOAD)),
    )
    for patient_id in [*FEMALE_CANDIDATES, "SYNTH-PT-901"]:
        await single.evaluate_pair(
            EligibilityEvaluateRequest(patient_id=patient_id, nct_id=FEMALE_STUDY_NCT_ID),
            RECRUITER,
        )
    entries = await _entries(seeded, "MATCH_EVALUATED")
    singles = {entry.entity_id: entry for entry in entries[len(screened) :]}

    assert result.evaluated_count == len(screened) == len(singles) == 7
    timestamps = {"evaluated_at", "updated_at"}
    for entity_id, entry in screened.items():
        pair = singles[entity_id]
        assert entry.reason_for_change == pair.reason_for_change
        assert {k: v for k, v in entry.payload_snapshot.items() if k not in timestamps} == {
            k: v for k, v in pair.payload_snapshot.items() if k not in timestamps
        }
    verdicts = {e.entity_id.split(":")[0]: e.payload_snapshot["overall_status"] for e in entries}
    assert verdicts["SYNTH-PT-002"] == verdicts["SYNTH-PT-901"] == "POTENTIALLY_ELIGIBLE"


async def test_only_hard_rules_exclude_before_evaluation(seeded: AsyncSession) -> None:
    await _add_patient(seeded, "SYNTH-PT-901", age_years=None)
    await _add_patient(seeded, "SYNTH-PT-902", sex=None)
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _screen(seeded, transport)

    assert (result.registry_total, result.excluded_count, result.candidate_total) == (12, 4, 8)
    assert result.excluded_by_reason == {PreFilterExclusionReason.SEX_MISMATCH: 4}
    assert sorted(transport.patient_ids) == FEMALE_CANDIDATES  # missing data: no model call
    gaps = {e.patient_id: e.missing_information_flags for e in result.shortlist}
    assert gaps["SYNTH-PT-901"] == [MissingDemographic.AGE.flag]
    assert gaps["SYNTH-PT-902"] == [MissingDemographic.SEX.flag]
    (run,) = await _entries(seeded, "COHORT_SCREENING")
    assert run.payload_snapshot["excluded_patient_ids"] == MALE_PATIENTS
    stored = {e.entity_id.split(":")[0] for e in await _entries(seeded, "MATCH_EVALUATED")}
    assert stored.isdisjoint(MALE_PATIENTS)  # excluded patients are counted, not stored


# --- Reuse ---------------------------------------------------------------------------------------


async def test_fresh_matches_are_reused_without_an_llm_call(seeded: AsyncSession) -> None:
    first = await _screen(seeded, PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD))
    transport = PatientKeyedChatTransport()  # any model call would fail the test

    second = await _screen(seeded, transport)

    assert transport.patient_ids == []
    assert (second.reused_count, second.evaluated_count) == (first.evaluated_count, 0)
    assert {entry.source for entry in second.shortlist} == {CandidateSource.REUSED}
    assert [e.match_id for e in second.shortlist] == [e.match_id for e in first.shortlist]
    assert len(await _entries(seeded, "MATCH_EVALUATED")) == first.evaluated_count


async def test_match_with_a_changed_chart_fingerprint_is_re_evaluated(
    seeded: AsyncSession,
) -> None:
    await _screen(seeded, PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD))
    # An out-of-band chart change that leaves updated_at alone, so is_stale cannot see it: only
    # the fingerprint comparison can.
    await seeded.execute(
        update(SyntheticPatient)
        .where(SyntheticPatient.patient_id == "SYNTH-PT-004")
        .values(ecog_performance_status=2)
    )
    await seeded.commit()
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _screen(seeded, transport)

    assert transport.patient_ids == ["SYNTH-PT-004"]
    assert (result.reused_count, result.evaluated_count) == (5, 1)


async def test_screening_re_evaluates_matches_from_an_earlier_reasoning_version(
    seeded: AsyncSession,
) -> None:
    await _add_patient(seeded, "SYNTH-PT-901", age_years=None)  # decided by hard rules alone
    first = await _screen(seeded, PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD))
    # As stored before 2026-12-07: the model chose each clause's status, and no version was kept.
    await seeded.execute(update(TrialMatch).values(reasoning_version=None))
    await seeded.commit()
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    second = await _screen(seeded, transport)

    assert sorted(transport.patient_ids) == FEMALE_CANDIDATES  # every AI verdict redone
    assert (second.evaluated_count, second.reused_count) == (first.evaluated_count - 1, 1)
    reused = [e.patient_id for e in second.shortlist if e.source is CandidateSource.REUSED]
    assert reused == ["SYNTH-PT-901"]  # the hard-rule verdict had no model reasoning to outdate


async def test_screening_re_evaluates_ai_verdicts_from_another_model(seeded: AsyncSession) -> None:
    await _add_patient(seeded, "SYNTH-PT-901", age_years=None)  # decided by hard rules alone
    first = await _screen(seeded, PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD))
    # As if judged before the configured model was switched.
    await seeded.execute(
        update(TrialMatch)
        .where(TrialMatch.llm_model.is_not(None))
        .values(llm_model="an-earlier-model")
    )
    await seeded.commit()
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    second = await _screen(seeded, transport)

    assert sorted(transport.patient_ids) == FEMALE_CANDIDATES  # every AI verdict redone
    assert (second.evaluated_count, second.reused_count) == (first.evaluated_count - 1, 1)
    reused = [e.patient_id for e in second.shortlist if e.source is CandidateSource.REUSED]
    assert reused == ["SYNTH-PT-901"]  # no model judged it, so a model switch leaves it current


# --- Cap, ordering and resumption ----------------------------------------------------------------


async def test_run_reports_candidates_beyond_the_cap(seeded: AsyncSession) -> None:
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _screen(seeded, transport, max_candidates=2)

    assert sorted(transport.patient_ids) == ["SYNTH-PT-001", "SYNTH-PT-002"]
    assert (result.evaluated_count, result.not_evaluated_count) == (2, 4)
    assert result.ranking_applied is False
    (run,) = await _entries(seeded, "COHORT_SCREENING")
    assert run.payload_snapshot["not_evaluated_patient_ids"] == FEMALE_CANDIDATES[2:]


async def test_a_second_run_continues_where_the_first_stopped(seeded: AsyncSession) -> None:
    await _screen(seeded, PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD), max_candidates=2)
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    second = await _screen(seeded, transport, max_candidates=2)

    assert sorted(transport.patient_ids) == ["SYNTH-PT-004", "SYNTH-PT-007"]
    assert (second.reused_count, second.evaluated_count, second.not_evaluated_count) == (2, 2, 2)


async def _store_trial_vector(session: AsyncSession, text_: str) -> None:
    study_id = await session.scalar(select(Study.id).where(Study.nct_id == FEMALE_STUDY_NCT_ID))
    assert study_id is not None
    await StudyCriteriaEmbeddingRepository(session).upsert_embedding(
        study_id,
        embedding=keyword_vector(text_),
        source_sha256="synthetic",
        embedding_model=TEST_EMBEDDING_MODEL,
    )
    await session.commit()


async def test_candidates_beyond_the_cap_are_chosen_by_chart_similarity(
    seeded: AsyncSession,
) -> None:
    # A lung-cancer vector: SYNTH-PT-010 (NSCLC) is nearest, ahead of lower patient IDs.
    await _store_trial_vector(seeded, "lung")
    embeddings = EmbeddingTransport()
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _screen(
        seeded, transport, embedder=fake_embedding_client(embeddings), max_candidates=1
    )

    assert transport.patient_ids == ["SYNTH-PT-010"]
    assert (result.ranking_applied, result.not_evaluated_count) == (True, 5)
    # Only clinical facts are embedded: no identifier and no location.
    sent = "\n".join(text_ for batch in embeddings.inputs for text_ in batch)
    assert "SYNTH-PT" not in sent and "02115" not in sent and "42.3376" not in sent


async def test_candidates_are_evaluated_in_patient_id_order_without_a_trial_vector(
    seeded: AsyncSession,
) -> None:
    embeddings = EmbeddingTransport()
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _screen(
        seeded, transport, embedder=fake_embedding_client(embeddings), max_candidates=1
    )

    assert transport.patient_ids == ["SYNTH-PT-001"]
    assert result.ranking_applied is False
    assert embeddings.requests == []  # nothing to compare against, so no chart is sent


async def test_ranking_is_skipped_when_every_candidate_fits_the_cap(seeded: AsyncSession) -> None:
    await _store_trial_vector(seeded, "lung")
    embeddings = EmbeddingTransport()

    result = await _screen(
        seeded,
        PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD),
        embedder=fake_embedding_client(embeddings),
    )

    assert (result.ranking_applied, embeddings.requests) == (False, [])


async def test_embedding_outage_falls_back_to_patient_id_order(seeded: AsyncSession) -> None:
    await _store_trial_vector(seeded, "lung")
    embeddings = EmbeddingTransport()
    embeddings.fail_next(openai_error_response(503, "unavailable", "down"))
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _screen(
        seeded, transport, embedder=fake_embedding_client(embeddings), max_candidates=1
    )

    assert (transport.patient_ids, result.ranking_applied) == (["SYNTH-PT-001"], False)


# --- Failure isolation and concurrency -----------------------------------------------------------


async def test_one_failed_candidate_does_not_abort_the_run(seeded: AsyncSession) -> None:
    transport = PatientKeyedChatTransport(
        {"SYNTH-PT-002": openai_error_response(500, "server_error", "Synthetic outage")},
        default=ELIGIBLE_PAYLOAD,
    )

    result = await _screen(seeded, transport)

    assert [(f.patient_id, f.error_code) for f in result.failed] == [
        ("SYNTH-PT-002", "OPENAI_UNAVAILABLE")
    ]
    assert result.evaluated_count == 5
    stored = [e.entity_id for e in await _entries(seeded, "MATCH_EVALUATED")]
    assert f"SYNTH-PT-002:{FEMALE_STUDY_NCT_ID}" not in stored and len(stored) == 5
    assert await count_rows(seeded, TrialMatch) == 5


async def test_model_calls_never_exceed_the_concurrency_bound(seeded: AsyncSession) -> None:
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)
    service = _service(seeded, fake_reasoner(transport), max_concurrent_model_calls=2)

    await service.screen_cohort(CohortScreeningRequest(nct_id=FEMALE_STUDY_NCT_ID), RECRUITER)

    assert len(transport.patient_ids) == 6
    assert transport.peak_in_flight == 2  # bounded, and the calls really did overlap


async def test_screening_without_openai_still_records_hard_rule_decisions(
    seeded: AsyncSession,
) -> None:
    await _add_patient(seeded, "SYNTH-PT-901", age_years=None)

    result = await _screen(seeded, transport=None)

    assert {f.error_code for f in result.failed} == {"OPENAI_UNAVAILABLE"}
    assert sorted(f.patient_id for f in result.failed) == FEMALE_CANDIDATES
    assert [e.patient_id for e in result.shortlist] == ["SYNTH-PT-901"]
    assert result.shortlist[0].overall_status is EligibilityStatus.POTENTIALLY_ELIGIBLE


async def test_screening_takes_the_per_trial_lock(seeded: AsyncSession) -> None:
    await _screen(seeded, PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD))

    # Transaction-scoped: still held, since the per-test outer transaction is open.
    held = await seeded.scalar(
        text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 72002 "
            "AND pid = pg_backend_pid()"
        )
    )
    assert held == 1


async def test_screening_unknown_trial_is_not_found(seeded: AsyncSession) -> None:
    with pytest.raises(ResourceNotFoundError):
        await _screen(seeded, nct_id="NCT09999999")


# --- Shortlist order -----------------------------------------------------------------------------


async def test_shortlist_order_ignores_model_confidence(seeded: AsyncSession) -> None:
    def answer(payload: dict[str, Any], confidence: float) -> Any:
        return chat_completion_response(payload | {"model_reported_confidence": confidence})

    answers = {
        "SYNTH-PT-001": answer(ELIGIBLE_PAYLOAD, 0.1),
        "SYNTH-PT-002": answer(ELIGIBLE_PAYLOAD, 0.99),
        "SYNTH-PT-004": answer(MISSING_LVEF_PAYLOAD, 1.0),
    }
    transport = PatientKeyedChatTransport(answers, default=ELIGIBLE_PAYLOAD)

    result = await _screen(seeded, transport)

    order = [entry.patient_id for entry in result.shortlist]
    assert order.index("SYNTH-PT-001") < order.index("SYNTH-PT-002") < order.index("SYNTH-PT-004")
    assert order[-1] == "SYNTH-PT-004"  # most confident, but Potentially Eligible


SCREENING_NCT_ID = "NCT09990331"
BOSTON = {"zip_code": "02118", "latitude": 42.3601, "longitude": -71.0589}
HOUSTON = {"zip_code": "77030", "latitude": 29.7079, "longitude": -95.4010}
NO_LOCATION = {"city": None, "state": None, "zip_code": None, "latitude": None, "longitude": None}


async def test_candidate_without_a_site_in_radius_is_shortlisted_last_not_dropped(
    db_session: AsyncSession,
) -> None:
    await _add_patient(db_session, "SYNTH-PT-951", **HOUSTON)
    await _add_patient(db_session, "SYNTH-PT-952", **BOSTON)
    await _add_patient(db_session, "SYNTH-PT-953", **NO_LOCATION)
    study = eligibility_study(
        SCREENING_NCT_ID,
        locations=[
            facility_location(
                "Synthetic Cambridge Site",
                "Cambridge",
                latitude=42.3736,
                longitude=-71.1097,
                recruitment_status="RECRUITING",
            )
        ],
    )
    facilities = await FacilityRepository(db_session).upsert_many(study.locations)
    await StudyRepository(db_session).upsert_study(study, facilities)
    await db_session.commit()

    result = await _screen(
        db_session,
        PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD),
        nct_id=SCREENING_NCT_ID,
        radius_miles=100,
    )

    assert [(e.patient_id, e.nearest_site_status) for e in result.shortlist] == [
        ("SYNTH-PT-952", NearestSiteStatus.WITHIN_RADIUS),
        ("SYNTH-PT-951", NearestSiteStatus.NONE_WITHIN_RADIUS),
        ("SYNTH-PT-953", NearestSiteStatus.PATIENT_LOCATION_UNKNOWN),
    ]
    nearest = result.shortlist[0].nearest_site
    assert nearest is not None and nearest.facility_name == "Synthetic Cambridge Site"
    assert nearest.distance_miles is not None and nearest.distance_miles < 5
    assert result.shortlist[1].nearest_site is None


# --- Audit and privacy ---------------------------------------------------------------------------


async def test_run_is_audited_once_with_counts_and_each_stored_match_once(
    seeded: AsyncSession,
) -> None:
    transport = PatientKeyedChatTransport(
        {"SYNTH-PT-008": openai_error_response(500, "server_error", "Synthetic outage")},
        default=ELIGIBLE_PAYLOAD,
    )

    result = await _screen(seeded, transport, max_candidates=5)

    (run,) = await _entries(seeded, "COHORT_SCREENING")
    matches = await _entries(seeded, "MATCH_EVALUATED")
    assert (run.entity_type, run.entity_id) == ("cohort_screening", str(result.screening_id))
    assert (run.actor_id, run.actor_role) == ("recruiter-3", "RECRUITER")
    assert verify_entry(run) and all(verify_entry(entry) for entry in matches)
    assert len(matches) == result.evaluated_count == 4
    assert {(e.actor_id, e.actor_role) for e in matches} == {("recruiter-3", "RECRUITER")}
    snapshot = run.payload_snapshot
    assert snapshot["screening"]["max_candidates"] == 5
    assert snapshot["screening"]["failed"] == [
        {"patient_id": "SYNTH-PT-008", "error_code": "OPENAI_UNAVAILABLE"}
    ]
    assert snapshot["evaluated_patient_ids"] == FEMALE_CANDIDATES[:4]
    assert snapshot["not_evaluated_patient_ids"] == ["SYNTH-PT-010"]
    assert snapshot["shortlisted_patient_ids"] == [e.patient_id for e in result.shortlist]


async def test_screening_log_and_response_carry_no_patient_location(
    seeded: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    transport = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _screen(seeded, transport)

    # SYNTH-PT-001 lives at 02115 / 42.3376: neither may leave through any channel.
    (run,) = await _entries(seeded, "COHORT_SCREENING")
    channels = [
        result.model_dump_json(),
        json.dumps(run.payload_snapshot),
        *transport.request_bodies,
        *(json.dumps(record.__dict__, default=str) for record in caplog.records),
    ]
    for channel in channels:
        assert "02115" not in channel and "42.3376" not in channel
    assert any(r.message == "cohort_screening.completed" for r in caplog.records)
