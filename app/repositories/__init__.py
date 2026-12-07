"""Domain-focused persistence classes; they flush but never commit (the caller owns the UoW)."""

from app.repositories.audit_log_repository import AuditLogRepository, verify_entry
from app.repositories.facility_repository import FacilityRepository
from app.repositories.study_criteria_embedding_repository import StudyCriteriaEmbeddingRepository
from app.repositories.study_repository import StudyRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.repositories.trial_match_repository import TrialMatchRepository

__all__ = [
    "AuditLogRepository",
    "FacilityRepository",
    "StudyCriteriaEmbeddingRepository",
    "StudyRepository",
    "SyntheticPatientRepository",
    "TrialMatchRepository",
    "verify_entry",
]
