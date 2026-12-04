"""Typed async clients for external systems; responses are normalized before leaving here."""

from app.clients.clinical_trials import (
    ClinicalTrialsClient,
    NormalizedFacilityLocation,
    NormalizedStudy,
    normalize_age_years,
    normalize_sex,
)
from app.clients.llm_clinical_reasoner import LLMClinicalReasoner

__all__ = [
    "ClinicalTrialsClient",
    "LLMClinicalReasoner",
    "NormalizedFacilityLocation",
    "NormalizedStudy",
    "normalize_age_years",
    "normalize_sex",
]
