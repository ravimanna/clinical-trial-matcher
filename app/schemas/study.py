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
    embedded: int = Field(
        default=0, description="Trials whose searchable representation was created or refreshed."
    )
    embedding_pending: int = Field(
        default=0,
        description=(
            "Trials left without a current searchable representation (provider unavailable or "
            "not configured). They stay unranked until `POST /studies/embeddings/refresh`."
        ),
    )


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
    official_title: str | None
    interventions: list[dict[str, Any]] = Field(default_factory=list)
    eligibility_criteria_raw: str | None
    created_at: datetime
    study_facilities: list[StudyFacilityRead] = Field(default_factory=list)


class PaginatedStudiesResponse(Page[StudySummaryRead]):
    pass


# --- Searchable representation (US-3.1) -------------------------------------------------------

# Bounds one operator refresh, so a single request cannot embed an unbounded catalog.
EMBEDDING_REFRESH_MAX_LIMIT = 200


class StudyEmbeddingSource(BaseModel):
    """Internal transfer record: the study fields a searchable representation is built from."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: UUID
    nct_id: str
    brief_title: str
    conditions: list[str] = Field(default_factory=list)
    eligibility_criteria_raw: str | None = None


class StoredEmbedding(BaseModel):
    """Internal transfer record: what a stored vector was computed from."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    source_sha256: str
    embedding_model: str


class StudyEmbeddingRefreshRequest(BaseModel):
    limit: int = Field(default=50, ge=1, le=EMBEDDING_REFRESH_MAX_LIMIT)


class StudyEmbeddingRefreshResult(BaseModel):
    examined: int = Field(description="Trials in the catalog.")
    refreshed: int = Field(description="Trials embedded by this request.")
    pending: int = Field(description="Trials still missing or out of date after this request.")
