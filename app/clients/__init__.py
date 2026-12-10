"""Typed async clients for external systems; responses are normalized before leaving here."""

from app.clients.census_gazetteer_client import CensusGazetteerClient
from app.clients.clinical_trials import ClinicalTrialsClient, normalize_age_years, normalize_sex
from app.clients.embedding_client import EmbeddingClient
from app.clients.llm_clinical_reasoner import LLMClinicalReasoner
from app.clients.redacting_openai_client import RedactingOpenAIClient

__all__ = [
    "CensusGazetteerClient",
    "ClinicalTrialsClient",
    "EmbeddingClient",
    "LLMClinicalReasoner",
    "RedactingOpenAIClient",
    "normalize_age_years",
    "normalize_sex",
]
