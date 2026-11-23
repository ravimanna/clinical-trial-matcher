"""Eligibility contracts: deterministic pre-filter results (US-2.2)."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PreFilterExclusionReason(StrEnum):
    """Hard, rule-based exclusions decided without any LLM reasoning."""

    STUDY_NOT_RECRUITING = "STUDY_NOT_RECRUITING"
    MISSING_DEMOGRAPHICS = "MISSING_DEMOGRAPHICS"
    AGE_BELOW_MINIMUM = "AGE_BELOW_MINIMUM"
    AGE_ABOVE_MAXIMUM = "AGE_ABOVE_MAXIMUM"
    SEX_MISMATCH = "SEX_MISMATCH"


class PreFilterResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool
    exclusion_reasons: list[PreFilterExclusionReason] = Field(default_factory=list)
    patient_id: str
    nct_id: str

    @model_validator(mode="after")
    def _verdict_matches_reasons(self) -> "PreFilterResult":
        # A pass with reasons, or a fail without them, would be an unexplainable audit record.
        if self.passed and self.exclusion_reasons:
            raise ValueError("A passing pre-filter result must not carry exclusion reasons.")
        if not self.passed and not self.exclusion_reasons:
            raise ValueError("A failing pre-filter result must state at least one reason.")
        if len(set(self.exclusion_reasons)) != len(self.exclusion_reasons):
            raise ValueError("exclusion_reasons must not repeat a reason.")
        return self
