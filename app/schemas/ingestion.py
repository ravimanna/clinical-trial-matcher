"""Internal transfer records between an external-API client and the persistence layer.

Clients produce these already-normalized records; repositories consume them. Neither layer imports
the other. Field names deliberately match the ORM columns they are persisted into.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# "ALL" is the registry's value for "no sex restriction"; also the safe default when absent.
DEFAULT_SEX = "ALL"


class NormalizedFacilityLocation(BaseModel):
    model_config = ConfigDict(frozen=True)

    facility_name: str
    city: str | None = None
    state: str | None = None
    zip_code: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    recruitment_status: str | None = None
    local_contact_name: str | None = None
    local_contact_email: str | None = None


class NormalizedStudy(BaseModel):
    model_config = ConfigDict(frozen=True)

    nct_id: str
    brief_title: str
    official_title: str | None = None
    overall_status: str
    phase: str | None = None
    conditions: list[str] = Field(default_factory=list)
    interventions: list[dict[str, Any]] = Field(default_factory=list)
    eligibility_criteria_raw: str | None = None
    sex: str = DEFAULT_SEX
    min_age_years: int | None = None
    max_age_years: int | None = None
    healthy_volunteers: bool = False
    locations: list[NormalizedFacilityLocation] = Field(default_factory=list)
