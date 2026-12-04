"""Internal transfer records between an external-API client and the persistence layer.

Clients produce these already-normalized records; repositories consume them. Neither layer imports
the other. Field names deliberately match the ORM columns they are persisted into.
"""

from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.hashing import facility_canonical_key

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

    @property
    def canonical_key(self) -> str:
        """The facility master-data natural key this location deduplicates to."""
        return facility_canonical_key(self.facility_name, self.city, self.state, self.country)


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


def missing_field_updates(
    current: object, incoming: object, fields: Iterable[str]
) -> dict[str, Any]:
    """The fill-only-missing rule: `incoming` values for the `fields` that `current` lacks.

    Works on a normalized record or an ORM entity alike, so the in-memory merge of duplicate
    listings and the backfill of stored master data apply one rule. Existing non-null values are
    never overwritten: curated data wins over later registry noise.
    """
    return {
        field: getattr(incoming, field)
        for field in fields
        if getattr(current, field) is None and getattr(incoming, field) is not None
    }
