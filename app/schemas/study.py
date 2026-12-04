"""Study ingestion and catalog API contracts (US-1.2, US-1.4)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.facility import FacilityRead
from app.schemas.pagination import Page

# ClinicalTrials.gov identifiers are "NCT" followed by exactly eight digits.
NCT_ID_PATTERN = r"^NCT\d{8}$"
# Mirrors studies.nct_id (String(20)), so oversized input is a 422 rather than a DB error.
NCT_ID_MAX_LENGTH = 20


class StudyIngestRequest(BaseModel):
    condition: str | None = None
    intervention: str | None = None
    overall_status: list[str] | None = None
    page_size: int = Field(default=20, ge=1, le=50)


class StudyIngestResponse(BaseModel):
    fetched: int
    created: int
    updated: int
    nct_ids: list[str] = Field(default_factory=list)


class StudyFacilityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    recruitment_status: str | None
    local_contact_name: str | None
    local_contact_email: str | None
    facility: FacilityRead


class StudySummaryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    nct_id: str
    brief_title: str
    overall_status: str
    phase: str | None
    conditions: list[str] = Field(default_factory=list)
    sex: str
    min_age_years: int | None
    max_age_years: int | None
    healthy_volunteers: bool
    last_synced_at: datetime


class StudyDetailRead(StudySummaryRead):
    # criteria_embedding is deliberately absent: a 1536-float vector is internal retrieval state.
    official_title: str | None
    interventions: list[dict[str, Any]] = Field(default_factory=list)
    eligibility_criteria_raw: str | None
    created_at: datetime
    study_facilities: list[StudyFacilityRead] = Field(default_factory=list)


class PaginatedStudiesResponse(Page[StudySummaryRead]):
    pass
