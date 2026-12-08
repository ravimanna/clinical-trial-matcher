"""Eligibility contracts.

- Deterministic pre-filter results (US-2.2).
- Clause-by-clause LLM reasoning (US-2.3): the inputs sent to the reasoner, the structured output
  contract it must return (`ClinicalAssessmentResponse`), and the assessment code derives from it
  (`TrialClinicalAssessment`), including the deterministic clinical-safety guardrail.
- Persisted single-pair evaluations (US-2.4): request, internal upsert record, and read DTOs.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import (
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    SkipValidation,
    computed_field,
    model_validator,
)

from app.schemas.match_review import (
    MatchReviewRead,
    ReviewStatus,
    review_of_evaluation,
    review_status_of,
)
from app.schemas.pagination import Page
from app.schemas.study import NCT_ID_MAX_LENGTH, NCT_ID_PATTERN
from app.schemas.synthetic_patient import (
    SYNTHETIC_PATIENT_ID_MAX_LENGTH,
    SYNTHETIC_PATIENT_ID_PATTERN,
    PatientBiomarker,
    PatientCondition,
    PatientLabResult,
)


class PreFilterExclusionReason(StrEnum):
    """Hard, rule-based exclusions decided from recorded facts, without any LLM reasoning."""

    STUDY_NOT_RECRUITING = "STUDY_NOT_RECRUITING"
    AGE_BELOW_MINIMUM = "AGE_BELOW_MINIMUM"
    AGE_ABOVE_MAXIMUM = "AGE_ABOVE_MAXIMUM"
    SEX_MISMATCH = "SEX_MISMATCH"


class MissingDemographic(StrEnum):
    """A demographic the study restricts on but the chart does not record: a data gap to fill,
    never an exclusion, so a charting omission cannot cost the patient a trial."""

    AGE = "AGE"
    SEX = "SEX"

    @property
    def flag(self) -> str:
        """The missing-information flag shown to the coordinator, naming what to record."""
        return f"{self.value.capitalize()} not recorded in chart"


def _has_duplicates(items: list[Any]) -> bool:
    return len(set(items)) != len(items)


class PreFilterResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool
    exclusion_reasons: list[PreFilterExclusionReason] = Field(default_factory=list)
    missing_demographics: list[MissingDemographic] = Field(default_factory=list)
    patient_id: str
    nct_id: str

    @property
    def excluded(self) -> bool:
        """A recorded fact rules the patient out (as opposed to data merely being missing)."""
        return bool(self.exclusion_reasons)

    @model_validator(mode="after")
    def _verdict_matches_findings(self) -> "PreFilterResult":
        # A pass with findings, or a fail without them, would be an unexplainable audit record.
        has_findings = bool(self.exclusion_reasons or self.missing_demographics)
        if self.passed and has_findings:
            raise ValueError("A passing pre-filter result must not carry findings.")
        if not self.passed and not has_findings:
            raise ValueError("A failing pre-filter result must state at least one finding.")
        if _has_duplicates(self.exclusion_reasons) or _has_duplicates(self.missing_demographics):
            raise ValueError("Pre-filter findings must not repeat.")
        return self


# --- Clause-by-clause clinical reasoning (US-2.3) ---------------------------------------------


class EligibilityStatus(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    POTENTIALLY_ELIGIBLE = "POTENTIALLY_ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"


class ClauseType(StrEnum):
    INCLUSION = "INCLUSION"
    EXCLUSION = "EXCLUSION"


class ClauseStatus(StrEnum):
    SATISFIED = "SATISFIED"
    VIOLATED = "VIOLATED"
    UNKNOWN_NEEDS_LABS = "UNKNOWN_NEEDS_LABS"


class ConditionAnswer(StrEnum):
    """The model's answer to one question: does the chart show the patient has, or meets, what
    the criterion describes? Deliberately says nothing about whether that helps or hurts."""

    YES = "YES"
    NO = "NO"
    UNKNOWN = "UNKNOWN"


# The direction of a criterion is applied here, never by the model (US-2.3, 2026-12-07). Asked
# for SATISFIED / VIOLATED, the model had to reason through a double negative on exclusions, and
# reversed it: "EGFR activating mutations" came back VIOLATED for a chart reading "EGFR NEGATIVE".
_CLAUSE_STATUS: dict[tuple[ClauseType, ConditionAnswer], ClauseStatus] = {
    (ClauseType.INCLUSION, ConditionAnswer.YES): ClauseStatus.SATISFIED,
    (ClauseType.INCLUSION, ConditionAnswer.NO): ClauseStatus.VIOLATED,
    (ClauseType.EXCLUSION, ConditionAnswer.YES): ClauseStatus.VIOLATED,
    (ClauseType.EXCLUSION, ConditionAnswer.NO): ClauseStatus.SATISFIED,
}


def clause_status(clause_type: ClauseType, answer: ConditionAnswer) -> ClauseStatus:
    """What the model's answer means for eligibility, given the criterion's direction."""
    return _CLAUSE_STATUS.get((clause_type, answer), ClauseStatus.UNKNOWN_NEEDS_LABS)


# Which reasoning contract produced a stored verdict; batches reuse only the current one (US-3.3).
# Null: the model chose each status itself. "2": the model answers ConditionAnswer and code
# derives the status. "3": "2" plus the worked example that stops trastuzumab being read as an
# antibody-drug conjugate (model-evaluations E-11); bumped so reused verdicts never show that
# misreading to a reviewer.
REASONING_CONTRACT_VERSION = "3"


# The exact evidence text the reasoner must write when the chart holds nothing relevant.
NOT_DOCUMENTED_EVIDENCE = "Not documented in chart"


def cites_no_chart_evidence(patient_evidence: str) -> bool:
    """True when the evidence is the "Not documented in chart" marker (case/period-tolerant)."""
    return patient_evidence.strip().rstrip(".").casefold() == NOT_DOCUMENTED_EVIDENCE.casefold()


class CriterionItem(BaseModel):
    """One numbered top-level bullet of a trial's eligibility criteria (`I1`, `E3`, ...)."""

    model_config = ConfigDict(frozen=True)

    criterion_id: str
    clause_type: ClauseType
    text: str


def normalized_criterion_id(criterion_id: str | None) -> str | None:
    """Criterion IDs as numbered by the splitter (`I3`), whatever case the model wrote."""
    return criterion_id.strip().upper() if criterion_id else None


def criteria_not_evaluated_flag(criterion_ids: list[str]) -> str:
    return f"Criteria not evaluated: {', '.join(criterion_ids)}"


CRITERIA_NOT_NUMBERED_FLAG = (
    "Eligibility criteria could not be split into numbered items; completeness not checked"
)


class ClauseEvaluation(BaseModel):
    """One atomic inclusion/exclusion criterion judged against the patient chart."""

    model_config = ConfigDict(extra="forbid")

    # Nullable with a default: matches stored before criteria were numbered have no ID.
    criterion_id: str | None = Field(
        default=None,
        description=(
            "ID of the numbered criterion this clause answers (e.g. I3, E1); null only when the "
            "criteria were given as free text."
        ),
    )
    clause_type: ClauseType
    criterion_text: str = Field(min_length=1)
    status: ClauseStatus
    # An explicit chart citation, or NOT_DOCUMENTED_EVIDENCE; never an inferred value.
    patient_evidence: str = Field(min_length=1)
    patient_meets_condition: ConditionAnswer | None = Field(
        default=None,
        description=(
            "The model's own answer: whether the chart shows the patient has what the criterion "
            "describes. `status` is derived from it and the clause type by code. Null for clauses "
            "stored before the model answered this way."
        ),
    )


CLAUSE_COVERAGE_FLAGS: dict[ClauseType, str] = {
    ClauseType.INCLUSION: "No inclusion criteria were evaluated",
    ClauseType.EXCLUSION: "No exclusion criteria were evaluated",
}
CRITERIA_UNAVAILABLE_FLAG = "Trial eligibility criteria text unavailable"
MODEL_REPORTED_CONFIDENCE_DESCRIPTION = (
    "The model's self-reported confidence in overall_status. Uncalibrated: not a probability. "
    "Null when no model produced the verdict."
)


class TrialClinicalAssessment(BaseModel):
    """Structured LLM verdict for one (trial, patient) pair, with a deterministic safety floor."""

    model_config = ConfigDict(extra="forbid")

    overall_status: EligibilityStatus
    model_reported_confidence: float | None = Field(
        default=None, ge=0.0, le=1.0, description=MODEL_REPORTED_CONFIDENCE_DESCRIPTION
    )
    summary_rationale: str = Field(min_length=1)
    clause_evaluations: list[ClauseEvaluation] = Field(default_factory=list)
    missing_information_flags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _apply_clinical_safety_guardrail(self) -> "TrialClinicalAssessment":
        # A clause decided without chart evidence is a guess, whichever way it went: a VIOLATED
        # one wrongly sinks the whole verdict (false negative), a SATISFIED one wrongly clears a
        # criterion (false positive). Absence of a record decides nothing, so it stays unknown.
        # Applied here, on the LLM output contract, not on ClauseEvaluation, which also reads
        # back stored matches that must be shown exactly as they were evaluated and audited.
        for clause in self.clause_evaluations:
            if clause.status is not ClauseStatus.UNKNOWN_NEEDS_LABS and cites_no_chart_evidence(
                clause.patient_evidence
            ):
                clause.status = ClauseStatus.UNKNOWN_NEEDS_LABS

        # The LLM's own overall verdict is never trusted over its clause findings. A false-positive
        # ELIGIBLE could route a patient to enrollment while a violated exclusion or an unperformed
        # required test (labs, LVEF, imaging) is unresolved, so the verdict is capped
        # deterministically. A violation outranks missing data: it already rules the patient out.
        statuses = {clause.status for clause in self.clause_evaluations}
        if ClauseStatus.VIOLATED in statuses:
            self.overall_status = EligibilityStatus.INELIGIBLE
        elif ClauseStatus.UNKNOWN_NEEDS_LABS in statuses or self.missing_information_flags:
            self.overall_status = EligibilityStatus.POTENTIALLY_ELIGIBLE
        elif self.overall_status is EligibilityStatus.ELIGIBLE:
            # "Every clause satisfied" is vacuously true when the model evaluated none: an
            # ELIGIBLE that checked no inclusion or no exclusion criterion is unsupported.
            evaluated = {clause.clause_type for clause in self.clause_evaluations}
            uncovered = [CLAUSE_COVERAGE_FLAGS[t] for t in ClauseType if t not in evaluated]
            if uncovered:
                self.missing_information_flags = uncovered
                self.overall_status = EligibilityStatus.POTENTIALLY_ELIGIBLE
        return self

    def with_added_flags(self, flags: list[str]) -> "TrialClinicalAssessment":
        """A copy with `flags` appended (duplicates skipped), re-validated so the safety
        guardrail above caps the verdict: an added missing-data flag can never leave an
        ELIGIBLE standing."""
        new = [flag for flag in flags if flag not in self.missing_information_flags]
        if not new:
            return self
        return TrialClinicalAssessment.model_validate(
            self.model_dump()
            | {"missing_information_flags": [*self.missing_information_flags, *new]}
        )


class ClauseFinding(BaseModel):
    """One clause as the model reports it: a fact about the chart, never a verdict."""

    model_config = ConfigDict(extra="forbid")

    criterion_id: str | None = Field(
        default=None,
        description=(
            "ID of the numbered criterion this clause answers (e.g. I3, E1); null only when the "
            "criteria were given as free text."
        ),
    )
    clause_type: ClauseType
    criterion_text: str = Field(min_length=1)
    patient_meets_condition: ConditionAnswer = Field(
        description=(
            "Does the chart show the patient has, or meets, exactly what criterion_text "
            "describes? Answer about the text as written, whether it is an inclusion or an "
            "exclusion criterion: never about whether the answer helps eligibility."
        )
    )
    patient_evidence: str = Field(min_length=1)


class ClinicalAssessmentResponse(BaseModel):
    """The structured output the model must return (US-2.3). Never stored as such.

    `to_assessment()` turns it into a `TrialClinicalAssessment`: code, not the model, decides
    what each answer means for eligibility, and the assessment's validator then applies the
    evidence rule and the verdict cap.
    """

    model_config = ConfigDict(extra="forbid")

    overall_status: EligibilityStatus
    model_reported_confidence: float | None = Field(
        default=None, ge=0.0, le=1.0, description=MODEL_REPORTED_CONFIDENCE_DESCRIPTION
    )
    summary_rationale: str = Field(min_length=1)
    clause_findings: list[ClauseFinding] = Field(default_factory=list)
    missing_information_flags: list[str] = Field(default_factory=list)

    def to_assessment(self, criteria: list[CriterionItem]) -> TrialClinicalAssessment:
        """The assessment, with each clause's direction and status decided in code.

        A clause answering a numbered criterion takes its type from that criterion (our
        splitter's `I`/`E` numbering), never from the model's copy of it. Free-text criteria
        keep the model's type: they are already flagged and capped at Potentially Eligible.
        """
        types = {item.criterion_id: item.clause_type for item in criteria}
        clauses = []
        for finding in self.clause_findings:
            clause_type = types.get(
                normalized_criterion_id(finding.criterion_id) or "", finding.clause_type
            )
            clauses.append(
                {
                    "criterion_id": finding.criterion_id,
                    "clause_type": clause_type,
                    "criterion_text": finding.criterion_text,
                    "status": clause_status(clause_type, finding.patient_meets_condition),
                    "patient_evidence": finding.patient_evidence,
                    "patient_meets_condition": finding.patient_meets_condition,
                }
            )
        return TrialClinicalAssessment.model_validate(
            {
                "overall_status": self.overall_status,
                "model_reported_confidence": self.model_reported_confidence,
                "summary_rationale": self.summary_rationale,
                "clause_evaluations": clauses,
                "missing_information_flags": list(self.missing_information_flags),
            }
        )


class TrialCriteriaContext(BaseModel):
    """Internal transfer record: the trial fields the reasoner needs (built from a `Study`)."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    nct_id: str
    brief_title: str
    conditions: list[str] = Field(default_factory=list)
    eligibility_criteria_raw: str | None = None
    # The criteria split into numbered bullets; empty when the text could not be split. When
    # present, these replace the raw text in the LLM payload and define required coverage.
    criteria: list[CriterionItem] = Field(default_factory=list)
    min_age_years: int | None = None
    max_age_years: int | None = None
    sex: str


class StudyEvaluationRecord(BaseModel):
    """The trial facts an evaluation relies on: the hard-rule inputs (status, age limits, sex)
    and what the model is shown (title, conditions, criteria text).

    Built from a `Study` row or from its STUDY_INGESTED audit snapshot; the two must agree, so a
    match can reference the trial version it judged instead of copying it.
    """

    model_config = ConfigDict(from_attributes=True, frozen=True)

    nct_id: str
    brief_title: str
    overall_status: str
    conditions: list[str] = Field(default_factory=list)
    eligibility_criteria_raw: str | None = None
    sex: str
    min_age_years: int | None = None
    max_age_years: int | None = None


class PatientClinicalContext(BaseModel):
    """Internal transfer record: the chart fields the reasoner needs (built from a patient).

    Location (city, zip, coordinates) is deliberately absent: it is irrelevant to clinical
    criteria, so it is never sent to the LLM provider.
    """

    model_config = ConfigDict(from_attributes=True, frozen=True)

    patient_id: str
    age_years: int | None = None
    sex: str | None = None
    conditions: list[PatientCondition] = Field(default_factory=list)
    biomarkers: list[PatientBiomarker] = Field(default_factory=list)
    lab_results: list[PatientLabResult] = Field(default_factory=list)
    medications: list[str] = Field(default_factory=list)
    ecog_performance_status: int | None = None


# --- Persisted single-pair evaluations (US-2.4) -----------------------------------------------


class EligibilityEvaluateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patient_id: str = Field(
        pattern=SYNTHETIC_PATIENT_ID_PATTERN, max_length=SYNTHETIC_PATIENT_ID_MAX_LENGTH
    )
    nct_id: str = Field(pattern=NCT_ID_PATTERN, max_length=NCT_ID_MAX_LENGTH)
    force_llm: bool = Field(
        default=False,
        description=(
            "Run LLM clause reasoning even when the deterministic pre-filter fails. The stored "
            "verdict stays INELIGIBLE: a failed hard rule is never overridden."
        ),
    )


class TrialMatchUpsertInput(BaseModel):
    """Internal transfer record from the service to the repository; names match the columns."""

    model_config = ConfigDict(frozen=True)

    synthetic_patient_id: uuid.UUID
    study_id: uuid.UUID
    prefilter_passed: bool
    prefilter_exclusion_reasons: list[str] = Field(default_factory=list)
    overall_status: str
    model_reported_confidence: float | None = None
    summary_rationale: str
    clause_evaluations: list[dict[str, Any]] = Field(default_factory=list)
    missing_information_flags: list[str] = Field(default_factory=list)
    llm_model: str | None = None
    force_llm: bool = False
    evaluated_at: datetime
    evaluated_criteria: list[dict[str, Any]] = Field(default_factory=list)
    evaluated_criteria_raw: str | None = None
    evaluated_criteria_sha256: str | None = None
    evaluated_patient_audit_entry_id: uuid.UUID | None = None
    evaluated_patient_sha256: str | None = None
    evaluated_study_audit_entry_id: uuid.UUID | None = None
    evaluated_study_sha256: str | None = None
    reasoning_version: str | None = None


class EligibilityEvaluation(BaseModel):
    """Internal record of one evaluation's decision, before anything is persisted.

    Produced by `EligibilityService._decide`; the criteria fields match `TrialMatchUpsertInput`
    and are filled only when the model ran (no model, no evaluated criteria).
    """

    model_config = ConfigDict(frozen=True)

    prefilter: PreFilterResult
    patient_context: PatientClinicalContext
    # Never re-validated: the assessment's safety validator mutates it in place, so wrapping it
    # here would re-cap a verdict the hard-rule hold already forced to INELIGIBLE (an excluded
    # patient with missing demographics would come back POTENTIALLY_ELIGIBLE).
    assessment: SkipValidation[TrialClinicalAssessment]
    llm_invoked: bool
    llm_model: str | None = None
    reasoning_version: str | None = None
    reason_for_change: str
    evaluated_criteria: list[dict[str, Any]] = Field(default_factory=list)
    evaluated_criteria_raw: str | None = None
    evaluated_criteria_sha256: str | None = None


class TrialMatchSummaryRead(BaseModel):
    """List entry. Built from a `TrialMatch` whose patient and study are eagerly loaded.

    `patient_id` / `nct_id` are the natural keys, read through the relationships; the row's own
    foreign keys are internal UUIDs and never exposed.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    patient_id: str = Field(validation_alias=AliasPath("synthetic_patient", "patient_id"))
    nct_id: str = Field(validation_alias=AliasPath("study", "nct_id"))
    study_brief_title: str = Field(validation_alias=AliasPath("study", "brief_title"))
    prefilter_passed: bool
    prefilter_exclusion_reasons: list[PreFilterExclusionReason] = Field(default_factory=list)
    overall_status: EligibilityStatus
    model_reported_confidence: float | None = Field(
        description=MODEL_REPORTED_CONFIDENCE_DESCRIPTION
    )
    missing_information_flags: list[str] = Field(default_factory=list)
    llm_model: str | None
    force_llm: bool
    evaluated_at: datetime
    updated_at: datetime
    # Inputs to is_stale only; excluded from every response and audit snapshot.
    study_last_synced_at: datetime = Field(
        validation_alias=AliasPath("study", "last_synced_at"), exclude=True
    )
    patient_updated_at: datetime = Field(
        validation_alias=AliasPath("synthetic_patient", "updated_at"), exclude=True
    )
    # Input to review_status only: the match's latest review, whichever evaluation it signed.
    last_review: MatchReviewRead | None = Field(
        default=None, validation_alias="latest_review", exclude=True
    )

    @computed_field(
        description=(
            "True when the study was re-synced or the patient chart updated after this "
            "evaluation: the verdict may no longer reflect current data. Re-evaluate before use."
        )
    )
    @property
    def is_stale(self) -> bool:
        return max(self.study_last_synced_at, self.patient_updated_at) > self.evaluated_at

    @computed_field(
        description=(
            "PENDING_REVIEW until a clinician reviews this evaluation; then ACCEPTED or REJECTED. "
            "A rejection never changes overall_status: a REJECTED result is not eligible for "
            "referral, whatever the AI said. Re-evaluation returns the match to PENDING_REVIEW."
        )
    )
    @property
    def review_status(self) -> ReviewStatus:
        return review_status_of(self.last_review, self.evaluated_at)


class TrialMatchRead(TrialMatchSummaryRead):
    summary_rationale: str
    clause_evaluations: list[ClauseEvaluation] = Field(default_factory=list)
    # What the AI was actually asked, frozen at evaluation time: the trial's text may be
    # re-ingested and renumbered later, and clause criterion_ids refer to this list.
    evaluated_criteria: list[CriterionItem] = Field(
        default_factory=list,
        description=(
            "The numbered criteria sent to the model (IDs referenced by clause_evaluations and "
            "'Criteria not evaluated' flags). Empty when no model ran, when the text could not "
            "be numbered (see evaluated_criteria_raw), or for matches stored before this field."
        ),
    )
    evaluated_criteria_raw: str | None = Field(
        default=None,
        description="The free-text criteria sent to the model when they could not be numbered.",
    )
    evaluated_criteria_sha256: str | None = Field(
        default=None,
        description=(
            "SHA-256 of the trial's eligibility criteria text as evaluated; compare with the "
            "current text to tell whether the criteria changed since. Null when no model ran."
        ),
    )
    evaluated_patient_audit_entry_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "The PATIENT_SEEDED audit entry holding the chart version this evaluation used "
            "(hard rules and, if it ran, the model). Null when that version could not be "
            "matched, or for matches stored before it was recorded."
        ),
    )
    evaluated_patient_sha256: str | None = Field(
        default=None,
        description="SHA-256 of the patient data the evaluation used (as sent to the model).",
    )
    evaluated_study_audit_entry_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "The STUDY_INGESTED audit entry holding the trial version this evaluation used. "
            "Null when that version could not be matched, or for matches stored before it was "
            "recorded."
        ),
    )
    evaluated_study_sha256: str | None = Field(
        default=None,
        description="SHA-256 of the trial facts the evaluation used (StudyEvaluationRecord).",
    )
    reasoning_version: str | None = Field(
        default=None,
        description=(
            "The reasoning contract the model answered under. Null when no model ran, or for "
            "matches from before it was recorded, when the model chose each clause's status "
            "itself; such matches are re-evaluated rather than reused by cohort screening."
        ),
    )


class TrialMatchDetailRead(TrialMatchRead):
    """One match for review: the chart as the model saw it, and what has changed since.

    The base fields come from the ORM row; the resolved ones default empty and are filled in by
    the service (they are not columns).
    """

    @computed_field(
        description=(
            "The latest review of this evaluation (who decided what, when and why), or null "
            "while it is pending. The full history is at `/matches/{match_id}/reviews`."
        )
    )
    @property
    def latest_review(self) -> MatchReviewRead | None:
        return review_of_evaluation(self.last_review, self.evaluated_at)

    evaluated_patient_chart: PatientClinicalContext | None = Field(
        default=None,
        description=(
            "The patient data the evaluation used, rebuilt from the referenced audit entry. "
            "Null when no chart version is referenced."
        ),
    )
    evaluated_patient_chart_verified: bool = Field(
        default=False,
        description=(
            "True only when the referenced audit entry passes its own integrity check and the "
            "rebuilt chart reproduces evaluated_patient_sha256."
        ),
    )
    evaluated_study: StudyEvaluationRecord | None = Field(
        default=None,
        description=(
            "The trial facts the evaluation used (status, age limits, sex, title, conditions, "
            "criteria text), rebuilt from the referenced audit entry. Null when no trial "
            "version is referenced."
        ),
    )
    evaluated_study_verified: bool = Field(
        default=False,
        description=(
            "True only when the referenced audit entry passes its own integrity check and the "
            "rebuilt record reproduces evaluated_study_sha256."
        ),
    )
    criteria_changed_since_evaluation: bool | None = Field(
        default=None,
        description="Whether the trial's criteria text differs now. Null when no model ran.",
    )
    patient_chart_changed_since_evaluation: bool | None = Field(
        default=None,
        description="Whether the patient's chart differs now. Null when not recorded.",
    )
    study_changed_since_evaluation: bool | None = Field(
        default=None,
        description="Whether any of the trial facts used differ now. Null when not recorded.",
    )


class PaginatedTrialMatchesResponse(Page[TrialMatchSummaryRead]):
    pass
