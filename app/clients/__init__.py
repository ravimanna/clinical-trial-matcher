"""Typed async clients for external systems; responses are normalized before leaving here."""

from app.clients.clinical_trials import (
    ClinicalTrialsClient,
    NormalizedFacilityLocation,
    NormalizedStudy,
    normalize_age_years,
    normalize_sex,
)

__all__ = [
    "ClinicalTrialsClient",
    "NormalizedFacilityLocation",
    "NormalizedStudy",
    "normalize_age_years",
    "normalize_sex",
]
