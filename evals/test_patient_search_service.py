"""PatientSearchService (US-3.4) against real Postgres and fake OpenAI transports.

All patients are synthetic. Each test runs in the conftest per-test transaction; `commit()` only
releases a savepoint. The search is for core patient SYNTH-PT-001 (54, female, HER2-positive
breast cancer, Boston 02115) unless a test says otherwise. Trial vectors come from
`keyword_vector()`, so a trial worded "breast her2" is nearer the chart than one worded "breast".
"""

import json
import logging
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients import EmbeddingClient, LLMClinicalReasoner
from app.core.exceptions import ResourceNotFoundError
from app.models import AuditLog, Study, TrialMatch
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
    SyntheticPatientUpsertInput,
)
from app.schemas.cohort_screening import CandidateSource
from app.schemas.patient_search import PatientSearchRead, PatientSearchRequest
from app.schemas.study_site import NearestSiteStatus
from app.services import EligibilityService, PatientSearchService
from evals.helpers import (
    core_patient,
    count_rows,
    eligibility_study,
    facility_location,
    load_core_scenarios,
)
from evals.openai_fakes import (
    CNS_CLAUSE,
    ECOG_CLAUSE,
    ELIGIBLE_PAYLOAD,
    MISSING_LVEF_PAYLOAD,
    TEST_EMBEDDING_MODEL,
    EmbeddingTransport,
    TrialKeyedChatTransport,
    assessment_payload,
    chat_completion_response,
    clause_payload,
    fake_embedding_client,
    fake_reasoner,
    keyword_vector,
    openai_error_response,
)

COORDINATOR = ActorContext(actor_id="coordinator-4", actor_role="COORDINATOR")
PATIENT_ID = "SYNTH-PT-001"
# Relevance to SYNTH-PT-001's chart, most similar first (see the module docstring). Numbered
# against relevance, so an order that falls back to NCT ID cannot pass for relevance order.
HER2_BREAST, HER2_BREAST_LUNG, BREAST, LUNG = (
    "NCT09990404",
    "NCT09990403",
    "NCT09990402",
    "NCT09990401",
)
RANKED = [HER2_BREAST, HER2_BREAST_LUNG, BREAST, LUNG]
WORDING = {
    HER2_BREAST: "breast her2",
    HER2_BREAST_LUNG: "breast her2 lung",
    BREAST: "breast",
    LUNG: "lung",
}
INELIGIBLE_PAYLOAD = assessment_payload(
    "INELIGIBLE",
    [
        clause_payload("SATISFIED"),
        ECOG_CLAUSE,
        clause_payload("SATISFIED", criterion_id="I3", criterion_text="LVEF >= 50%"),
        CNS_CLAUSE | {"status": "VIOLATED", "patient_evidence": "imaging: active brain metastases"},
    ],
)


def _service(
    session: AsyncSession,
    reasoner: LLMClinicalReasoner | None = None,
    embedder: EmbeddingClient | None = None,
    **options: Any,
) -> PatientSearchService:
    return PatientSearchService(
        SyntheticPatientRepository(session),
        StudyRepository(session),
        TrialMatchRepository(session),
        ZipCentroidRepository(session),
        AuditLogRepository(session),
        reasoner,
        embedder,
        **options,
    )


async def _search(
    session: AsyncSession,
    transport: TrialKeyedChatTransport | None = None,
    *,
    embeddings: EmbeddingTransport | None = None,
    patient_id: str = PATIENT_ID,
    **request: Any,
) -> PatientSearchRead:
    reasoner = fake_reasoner(transport) if transport is not None else None
    embedder = fake_embedding_client(embeddings or EmbeddingTransport())
    result = await _service(session, reasoner, embedder).search_trials(
        PatientSearchRequest(patient_id=patient_id, **request), COORDINATOR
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
    """A variant of SYNTH-PT-001, committed as arrangement."""
    data = core_patient(PATIENT_ID).model_dump(mode="json") | {"patient_id": patient_id}
    await SyntheticPatientRepository(session).upsert_patient(
        SyntheticPatientUpsertInput.model_validate(data | changes)
    )
    await session.commit()


async def _add_trial(
    session: AsyncSession, nct_id: str, wording: str | None = None, **overrides: Any
) -> None:
    """A recruiting trial with the synthetic criteria, and a stored vector when `wording` is
    given; committed as arrangement."""
    study = eligibility_study(nct_id, **({"sex": "ALL"} | overrides))
    facilities = await FacilityRepository(session).upsert_many(study.locations)
    stored, _ = await StudyRepository(session).upsert_study(study, facilities)
    if wording is not None:
        await StudyCriteriaEmbeddingRepository(session).upsert_embedding(
            stored.id,
            embedding=keyword_vector(wording),
            source_sha256="synthetic",
            embedding_model=TEST_EMBEDDING_MODEL,
        )
    await session.commit()


@pytest.fixture
async def seeded(db_session: AsyncSession) -> AsyncSession:
    """The ten core patients and four ranked recruiting trials open to SYNTH-PT-001."""
    patients = SyntheticPatientRepository(db_session)
    for item in load_core_scenarios().patients:
        await patients.upsert_patient(
            SyntheticPatientUpsertInput.model_validate(item.model_dump(mode="json"))
        )
    await db_session.commit()
    for nct_id in RANKED:
        await _add_trial(db_session, nct_id, WORDING[nct_id])
    return db_session


# --- One decision path --------------------------------------------------------------------------


async def test_search_verdicts_equal_single_pair_verdicts(seeded: AsyncSession) -> None:
    answers = {BREAST: chat_completion_response(MISSING_LVEF_PAYLOAD)}
    await _add_trial(seeded, "NCT09990405", eligibility_criteria_raw=None)  # hard rules only

    result = await _search(seeded, TrialKeyedChatTransport(answers, default=ELIGIBLE_PAYLOAD))
    searched = {entry.entity_id: entry for entry in await _entries(seeded, "MATCH_EVALUATED")}
    single = EligibilityService(
        SyntheticPatientRepository(seeded),
        StudyRepository(seeded),
        TrialMatchRepository(seeded),
        AuditLogRepository(seeded),
        fake_reasoner(TrialKeyedChatTransport(answers, default=ELIGIBLE_PAYLOAD)),
    )
    for nct_id in [*RANKED, "NCT09990405"]:
        await single.evaluate_pair(
            EligibilityEvaluateRequest(patient_id=PATIENT_ID, nct_id=nct_id), COORDINATOR
        )
    entries = await _entries(seeded, "MATCH_EVALUATED")
    singles = {entry.entity_id: entry for entry in entries[len(searched) :]}

    assert result.evaluated_count == len(searched) == len(singles) == 5
    timestamps = {"evaluated_at", "updated_at"}
    for entity_id, entry in searched.items():
        pair = singles[entity_id]
        assert entry.reason_for_change == pair.reason_for_change
        assert {k: v for k, v in entry.payload_snapshot.items() if k not in timestamps} == {
            k: v for k, v in pair.payload_snapshot.items() if k not in timestamps
        }
    verdicts = {r.nct_id: r.overall_status for r in result.results}
    assert verdicts[BREAST] == verdicts["NCT09990405"] == EligibilityStatus.POTENTIALLY_ELIGIBLE


async def test_only_hard_rules_exclude_trials(seeded: AsyncSession) -> None:
    await _add_trial(seeded, "NCT09990411", "breast her2", sex="MALE")
    await _add_trial(seeded, "NCT09990412", "breast her2", overall_status="COMPLETED")
    await _add_trial(seeded, "NCT09990413", "breast her2", sex="FEMALE")
    await _add_patient(seeded, "SYNTH-PT-902", sex=None)
    transport = TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _search(seeded, transport, patient_id="SYNTH-PT-902")

    # The male-only trial would exclude a recorded female; with sex unrecorded it stays in.
    assert result.candidate_total == 6
    assert "NCT09990412" not in transport.nct_ids  # not recruiting: a recorded fact excludes
    assert sorted(transport.nct_ids) == sorted(
        RANKED
    )  # restricted trials: no model call, data first
    gaps = {r.nct_id: r.missing_information_flags for r in result.results}
    assert gaps["NCT09990411"] == gaps["NCT09990413"] == [MissingDemographic.SEX.flag]


# --- Cap, relevance and reuse --------------------------------------------------------------------


async def test_search_reports_candidates_beyond_the_cap(seeded: AsyncSession) -> None:
    transport = TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _search(seeded, transport, max_trials=2)

    assert sorted(transport.nct_ids) == sorted([HER2_BREAST, HER2_BREAST_LUNG])  # most relevant
    assert (result.candidate_total, result.evaluated_count, result.not_evaluated_count) == (4, 2, 2)
    assert result.ranking_applied is True
    (search,) = await _entries(seeded, "PATIENT_SEARCH")
    assert search.payload_snapshot["not_evaluated_nct_ids"] == [BREAST, LUNG]


async def test_search_reuses_current_matches(seeded: AsyncSession) -> None:
    first = await _search(seeded, TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD), max_trials=2)
    transport = TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    second = await _search(seeded, transport, max_trials=2)

    assert sorted(transport.nct_ids) == sorted([BREAST, LUNG])  # continues where the first stopped
    assert (second.reused_count, second.evaluated_count, second.not_evaluated_count) == (2, 2, 0)
    reused = {r.nct_id: r.match_id for r in second.results if r.source is CandidateSource.REUSED}
    assert reused == {r.nct_id: r.match_id for r in first.results}


async def test_search_re_evaluates_a_trial_whose_facts_changed(seeded: AsyncSession) -> None:
    await _search(seeded, TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD))
    # An out-of-band change that leaves last_synced_at alone, so is_stale cannot see it: only the
    # trial's fingerprint can.
    await seeded.execute(update(Study).where(Study.nct_id == BREAST).values(max_age_years=80))
    await seeded.commit()
    transport = TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _search(seeded, transport)

    assert transport.nct_ids == [BREAST]
    assert (result.reused_count, result.evaluated_count) == (3, 1)


async def test_search_re_evaluates_ai_verdicts_from_another_model(seeded: AsyncSession) -> None:
    await _search(seeded, TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD))
    await seeded.execute(update(TrialMatch).values(llm_model="an-earlier-model"))
    await seeded.commit()
    transport = TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _search(seeded, transport)

    assert sorted(transport.nct_ids) == sorted(RANKED)
    assert (result.reused_count, result.evaluated_count) == (0, 4)


# --- Result order --------------------------------------------------------------------------------


async def test_results_order_ignores_model_confidence(seeded: AsyncSession) -> None:
    def answer(payload: dict[str, Any], confidence: float) -> Any:
        return chat_completion_response(payload | {"model_reported_confidence": confidence})

    transport = TrialKeyedChatTransport(
        {
            HER2_BREAST: answer(MISSING_LVEF_PAYLOAD, 1.0),  # most relevant and most confident
            HER2_BREAST_LUNG: answer(ELIGIBLE_PAYLOAD, 0.1),
            BREAST: answer(ELIGIBLE_PAYLOAD, 0.99),
            LUNG: answer(INELIGIBLE_PAYLOAD, 0.9),
        }
    )

    result = await _search(seeded, transport)

    # Eligible before Potentially Eligible; relevance, not confidence, between equal verdicts.
    assert [r.nct_id for r in result.results] == [HER2_BREAST_LUNG, BREAST, HER2_BREAST]
    assert [r.relevance_rank for r in result.results] == [2, 3, 1]
    assert result.ineligible_count == 1  # counted, not listed


# --- Failure isolation, concurrency and locking --------------------------------------------------


async def test_one_failed_trial_does_not_abort_the_search(seeded: AsyncSession) -> None:
    transport = TrialKeyedChatTransport(
        {BREAST: openai_error_response(500, "server_error", "Synthetic outage")},
        default=ELIGIBLE_PAYLOAD,
    )

    result = await _search(seeded, transport)

    assert [(f.nct_id, f.error_code) for f in result.failed] == [(BREAST, "OPENAI_UNAVAILABLE")]
    assert result.evaluated_count == 3
    assert BREAST not in [r.nct_id for r in result.results]
    assert await count_rows(seeded, TrialMatch) == 3


async def test_model_calls_never_exceed_the_concurrency_bound(seeded: AsyncSession) -> None:
    transport = TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD)
    service = _service(seeded, fake_reasoner(transport), max_concurrent_model_calls=2)

    await service.search_trials(PatientSearchRequest(patient_id=PATIENT_ID), COORDINATOR)

    assert len(transport.nct_ids) == 4
    assert transport.peak_in_flight == 2  # bounded, and the calls really did overlap


async def test_search_without_openai_still_records_hard_rule_decisions(
    seeded: AsyncSession,
) -> None:
    await _add_trial(seeded, "NCT09990405", eligibility_criteria_raw=None)
    service = _service(seeded)  # no reasoner and no embedder: OPENAI_API_KEY unset

    result = await service.search_trials(PatientSearchRequest(patient_id=PATIENT_ID), COORDINATOR)

    assert result.ranking_applied is False
    assert sorted(f.nct_id for f in result.failed) == sorted(RANKED)
    assert {f.error_code for f in result.failed} == {"OPENAI_UNAVAILABLE"}
    assert [(r.nct_id, r.overall_status) for r in result.results] == [
        ("NCT09990405", EligibilityStatus.POTENTIALLY_ELIGIBLE)
    ]


async def test_search_takes_the_per_patient_lock(seeded: AsyncSession) -> None:
    await _search(seeded, TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD))

    # Transaction-scoped: still held, since the per-test outer transaction is open.
    held = await seeded.scalar(
        text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 72003 "
            "AND pid = pg_backend_pid()"
        )
    )
    assert held == 1


async def test_search_for_an_unknown_patient_is_not_found(seeded: AsyncSession) -> None:
    with pytest.raises(ResourceNotFoundError):
        await _search(seeded, patient_id="SYNTH-PT-999")


# --- Sites ---------------------------------------------------------------------------------------


async def test_trial_without_a_site_in_radius_is_listed_not_dropped(
    db_session: AsyncSession,
) -> None:
    await _add_patient(db_session, PATIENT_ID)
    sites = {
        "NCT09990421": [
            facility_location("Synthetic Far Site", "Boston", latitude=42.40, longitude=-71.00),
            facility_location(
                "Synthetic Near Site", "Brookline", latitude=42.3318, longitude=-71.1212
            ),
            facility_location(
                "Synthetic Closed Site",
                "Boston",
                latitude=42.3376,
                longitude=-71.1046,
                recruitment_status="COMPLETED",
            ),
        ],
        "NCT09990422": [
            facility_location("Synthetic Houston Site", "Houston", latitude=29.71, longitude=-95.40)
        ],
        "NCT09990423": [facility_location("Synthetic Unplaced Site", None, state=None)],
    }
    for nct_id, locations in sites.items():
        await _add_trial(db_session, nct_id, locations=locations)

    result = await _search(
        db_session, TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD), radius_miles=50
    )

    by_trial = {r.nct_id: r for r in result.results}
    near = by_trial["NCT09990421"]
    assert near.nearest_site_status is NearestSiteStatus.WITHIN_RADIUS
    assert [s.facility_name for s in near.nearest_sites] == [
        "Synthetic Near Site",
        "Synthetic Far Site",
    ]  # nearest first; the closed site is never offered
    houston = by_trial["NCT09990422"]
    assert (houston.nearest_site_status, houston.nearest_sites) == (
        NearestSiteStatus.NONE_WITHIN_RADIUS,
        [],
    )
    unplaced = by_trial["NCT09990423"]
    assert unplaced.nearest_site_status is NearestSiteStatus.NONE_WITHIN_RADIUS
    assert unplaced.sites_distance_unknown_count == 1  # unknown, never out of range


async def test_patient_without_a_location_still_gets_every_result(db_session: AsyncSession) -> None:
    await _add_patient(
        db_session,
        "SYNTH-PT-953",
        city=None,
        state=None,
        zip_code=None,
        latitude=None,
        longitude=None,
    )
    await _add_trial(
        db_session,
        "NCT09990421",
        locations=[facility_location("Synthetic Near Site", latitude=42.33, longitude=-71.12)],
    )

    result = await _search(
        db_session, TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD), patient_id="SYNTH-PT-953"
    )

    assert [(r.nct_id, r.nearest_site_status) for r in result.results] == [
        ("NCT09990421", NearestSiteStatus.PATIENT_LOCATION_UNKNOWN)
    ]


# --- Audit and privacy ---------------------------------------------------------------------------


async def test_search_is_audited_once_and_each_stored_match_once(seeded: AsyncSession) -> None:
    transport = TrialKeyedChatTransport(
        {BREAST: openai_error_response(500, "server_error", "Synthetic outage")},
        default=ELIGIBLE_PAYLOAD,
    )

    result = await _search(seeded, transport, max_trials=3)

    (search,) = await _entries(seeded, "PATIENT_SEARCH")
    matches = await _entries(seeded, "MATCH_EVALUATED")
    assert (search.entity_type, search.entity_id) == ("patient_search", str(result.search_id))
    assert (search.actor_id, search.actor_role) == ("coordinator-4", "COORDINATOR")
    assert verify_entry(search) and all(verify_entry(entry) for entry in matches)
    assert len(matches) == result.evaluated_count == 2
    assert {(e.actor_id, e.actor_role) for e in matches} == {("coordinator-4", "COORDINATOR")}
    snapshot = search.payload_snapshot
    assert snapshot["search"]["patient_id"] == PATIENT_ID
    assert snapshot["search"]["failed"] == [{"nct_id": BREAST, "error_code": "OPENAI_UNAVAILABLE"}]
    assert snapshot["evaluated_nct_ids"] == [HER2_BREAST, HER2_BREAST_LUNG]
    assert snapshot["not_evaluated_nct_ids"] == [LUNG]
    assert snapshot["result_nct_ids"] == [r.nct_id for r in result.results]


async def test_search_log_and_response_carry_no_patient_location(
    seeded: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    embeddings = EmbeddingTransport()
    transport = TrialKeyedChatTransport(default=ELIGIBLE_PAYLOAD)

    result = await _search(seeded, transport, embeddings=embeddings)

    # SYNTH-PT-001 lives at 02115 / 42.3376: neither may leave through any channel.
    (search,) = await _entries(seeded, "PATIENT_SEARCH")
    channels = [
        result.model_dump_json(),
        json.dumps(search.payload_snapshot),
        *transport.request_bodies,
        *(text_ for batch in embeddings.inputs for text_ in batch),
        *(json.dumps(record.__dict__, default=str) for record in caplog.records),
    ]
    for channel in channels:
        assert "02115" not in channel and "42.3376" not in channel
    assert any(r.message == "patient_search.completed" for r in caplog.records)
