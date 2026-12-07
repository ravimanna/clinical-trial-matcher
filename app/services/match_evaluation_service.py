"""The one decide-then-record path for a patient–trial pair (US-2.4, shared by US-3.3).

`decide()` reaches the verdict without touching the database: deterministic pre-filter (US-2.2)
→ LLM clause reasoning (US-2.3, skipped when the pre-filter fails unless `force_llm`, and always
skipped when the trial has no criteria text) → final verdict (`app/domain/eligibility_verdict.py`).
Because it holds no session, a batch caller can run many decisions concurrently: `decide_many()`
is that fan-out, with the one concurrency bound every batch shares (decision D-13).

`record()` upserts the pair's `TrialMatch` and appends its `MATCH_EVALUATED` audit entry in the
caller's transaction. Callers decide before they record, so an upstream failure leaves nothing
behind, and every caller (single pair, cohort screening, patient search) stores byte-identical
results.
"""

import asyncio
import logging
import uuid
from collections.abc import Sequence
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.clients.llm_clinical_reasoner import LLMClinicalReasoner
from app.clients.openai_errors import not_configured as openai_not_configured
from app.core.audit_events import (
    AUDIT_ACTION_MATCH_EVALUATED,
    AUDIT_ACTION_PATIENT_SEEDED,
    AUDIT_ACTION_STUDY_INGESTED,
    AUDIT_ENTITY_STUDY,
    AUDIT_ENTITY_SYNTHETIC_PATIENT,
    AUDIT_ENTITY_TRIAL_MATCH,
)
from app.core.clock import utc_now
from app.core.exceptions import ExternalIntegrationError
from app.domain.eligibility_criteria import split_eligibility_criteria
from app.domain.eligibility_prefilter import evaluate_prefilter
from app.domain.eligibility_verdict import (
    FORCED_LLM_REASON,
    LLM_REASON,
    deterministic_assessment,
    finalize_llm_assessment,
)
from app.domain.input_fingerprint import evaluated_criteria_record, record_sha256
from app.models.audit_log import AuditLog
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.trial_match_repository import TrialMatchRepository
from app.schemas.actor_context import ActorContext
from app.schemas.eligibility import (
    EligibilityEvaluation,
    PatientClinicalContext,
    StudyEvaluationRecord,
    TrialCriteriaContext,
    TrialMatchRead,
    TrialMatchUpsertInput,
)

logger = logging.getLogger(__name__)

# Decision D-13: one bound on concurrent model calls for every batch evaluation.
MAX_CONCURRENT_MODEL_CALLS = 5

RecordT = TypeVar("RecordT", bound=BaseModel)


def record_from_entry(entry: AuditLog, model: type[RecordT]) -> RecordT | None:
    """The record an evaluation would have used, rebuilt from an audit entry's snapshot."""
    try:
        return model.model_validate(entry.payload_snapshot)
    except ValidationError:
        return None


class MatchEvaluationService:
    def __init__(
        self,
        trial_match_repository: TrialMatchRepository,
        audit_log_repository: AuditLogRepository,
        reasoner: LLMClinicalReasoner | None,
    ) -> None:
        self._matches = trial_match_repository
        self._audit = audit_log_repository
        # None when OPENAI_API_KEY is unset: decisions that need no model still work.
        self._reasoner = reasoner

    async def decide(
        self, study: StudyEvaluationRecord, patient: PatientClinicalContext, *, force_llm: bool
    ) -> EligibilityEvaluation:
        """The verdict for one pair. Reads and writes nothing; may call the LLM."""
        prefilter = evaluate_prefilter(study, patient)
        # Without criteria text the model has nothing to judge, and an empty clause list would
        # only ever be capped; skipping saves the call and states the real reason.
        criteria_available = bool((study.eligibility_criteria_raw or "").strip())
        llm_invoked = (prefilter.passed or force_llm) and criteria_available
        if not llm_invoked:
            assessment, reason = deterministic_assessment(
                prefilter, criteria_available=criteria_available
            )
            # No model ran, so no criteria were evaluated.
            return EligibilityEvaluation(
                prefilter=prefilter,
                patient_context=patient,
                assessment=assessment,
                llm_invoked=False,
                reason_for_change=reason,
            )

        reasoner = self._require_reasoner()
        trial = TrialCriteriaContext.model_validate(study.model_dump()).model_copy(
            update={"criteria": split_eligibility_criteria(study.eligibility_criteria_raw)}
        )
        assessment = await reasoner.assess(trial, patient)
        return EligibilityEvaluation(
            prefilter=prefilter,
            patient_context=patient,
            assessment=finalize_llm_assessment(assessment, prefilter),
            llm_invoked=True,
            llm_model=reasoner.model,
            reasoning_version=reasoner.reasoning_version,
            reason_for_change=LLM_REASON if prefilter.passed else FORCED_LLM_REASON,
            **evaluated_criteria_record(trial),
        )

    async def decide_many(
        self,
        pairs: Sequence[tuple[StudyEvaluationRecord, PatientClinicalContext]],
        *,
        max_concurrent: int = MAX_CONCURRENT_MODEL_CALLS,
    ) -> list[EligibilityEvaluation | ExternalIntegrationError]:
        """Every pair's verdict, in input order, with at most `max_concurrent` in flight.

        An upstream failure is returned in that pair's place, so one failure never aborts a batch.
        Touches no session, so the decisions may overlap.
        """
        semaphore = asyncio.Semaphore(max_concurrent)

        async def decide(
            study: StudyEvaluationRecord, patient: PatientClinicalContext
        ) -> EligibilityEvaluation | ExternalIntegrationError:
            async with semaphore:
                try:
                    return await self.decide(study, patient, force_llm=False)
                except ExternalIntegrationError as exc:
                    logger.warning(
                        "eligibility.decision_failed",
                        extra={
                            "nct_id": study.nct_id,
                            "patient_id": patient.patient_id,
                            "eligibility_error_code": exc.error_code,
                        },
                    )
                    return exc

        return list(await asyncio.gather(*(decide(study, patient) for study, patient in pairs)))

    async def record(
        self,
        evaluation: EligibilityEvaluation,
        study: StudyEvaluationRecord,
        *,
        study_id: uuid.UUID,
        synthetic_patient_id: uuid.UUID,
        force_llm: bool,
        actor: ActorContext,
    ) -> tuple[TrialMatchRead, bool]:
        """Upsert the pair's match and append its `MATCH_EVALUATED` entry, in one transaction."""
        # Every evaluation, hard-rule-only included, records the chart and trial versions it
        # used: a hard-rule verdict depends on age, sex and trial status just as much.
        input_versions = await self._input_versions(evaluation.patient_context, study)
        match, created = await self._matches.upsert_match(
            TrialMatchUpsertInput(
                synthetic_patient_id=synthetic_patient_id,
                study_id=study_id,
                prefilter_passed=evaluation.prefilter.passed,
                prefilter_exclusion_reasons=[
                    r.value for r in evaluation.prefilter.exclusion_reasons
                ],
                **evaluation.assessment.model_dump(mode="json"),
                llm_model=evaluation.llm_model,
                force_llm=force_llm,
                evaluated_at=utc_now(),
                evaluated_criteria=evaluation.evaluated_criteria,
                evaluated_criteria_raw=evaluation.evaluated_criteria_raw,
                evaluated_criteria_sha256=evaluation.evaluated_criteria_sha256,
                reasoning_version=evaluation.reasoning_version,
                **input_versions,
            )
        )
        result = TrialMatchRead.model_validate(match)
        await self._audit.log_event(
            entity_type=AUDIT_ENTITY_TRIAL_MATCH,
            entity_id=f"{result.patient_id}:{result.nct_id}",
            action=AUDIT_ACTION_MATCH_EVALUATED,
            actor_id=actor.actor_id,
            actor_role=actor.actor_role,
            reason_for_change=evaluation.reason_for_change,
            payload_snapshot=result.model_dump(mode="json"),
        )
        return result, created

    async def _input_versions(
        self, patient: PatientClinicalContext, study: StudyEvaluationRecord
    ) -> dict[str, Any]:
        patient_entry, patient_sha = await self._version_reference(
            patient, AUDIT_ENTITY_SYNTHETIC_PATIENT, patient.patient_id, AUDIT_ACTION_PATIENT_SEEDED
        )
        study_entry, study_sha = await self._version_reference(
            study, AUDIT_ENTITY_STUDY, study.nct_id, AUDIT_ACTION_STUDY_INGESTED
        )
        return {
            "evaluated_patient_audit_entry_id": patient_entry,
            "evaluated_patient_sha256": patient_sha,
            "evaluated_study_audit_entry_id": study_entry,
            "evaluated_study_sha256": study_sha,
        }

    async def _version_reference(
        self, used: BaseModel, entity_type: str, entity_id: str, action: str
    ) -> tuple[uuid.UUID | None, str]:
        """Point the match at the ledger entry holding the version of `used` it relied on.

        The latest entry is that version unless a re-seed / re-ingest committed between reading
        the row and this lookup; the digest comparison catches that, and the reference is then
        left empty rather than pointing at the wrong version.
        """
        fingerprint = record_sha256(used)
        entry = await self._audit.latest_event(
            entity_type=entity_type, entity_id=entity_id, action=action
        )
        rebuilt = record_from_entry(entry, type(used)) if entry is not None else None
        if entry is None or rebuilt is None or record_sha256(rebuilt) != fingerprint:
            logger.warning(
                "eligibility.input_version_unreferenced",
                extra={
                    "reference_entity_type": entity_type,
                    "reference_entity_id": entity_id,
                    "reference_audit_entry_found": entry is not None,
                },
            )
            return None, fingerprint
        return entry.id, fingerprint

    def _require_reasoner(self) -> LLMClinicalReasoner:
        if self._reasoner is None:
            raise openai_not_configured()
        return self._reasoner
