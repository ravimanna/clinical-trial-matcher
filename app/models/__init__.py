"""ORM entity registry.

SQLAlchemy registers a table on `Base.metadata` only when its module is imported, and
`alembic/env.py` discovers tables solely via `import app.models`. Every model module added to
this package MUST be imported here, otherwise autogenerate silently omits its table (or emits a
`drop_table` for one that already exists). Enforced by `evals/test_architecture_guardrails.py`.
"""

from app.models.audit_log import AuditLog
from app.models.facility import Facility
from app.models.match_review import MatchReview
from app.models.study import Study
from app.models.study_criteria_embedding import StudyCriteriaEmbedding
from app.models.study_facility import StudyFacility
from app.models.synthetic_patient import SyntheticPatient
from app.models.trial_match import TrialMatch
from app.models.zip_centroid import ZipCentroid

__all__ = [
    "AuditLog",
    "Facility",
    "MatchReview",
    "Study",
    "StudyCriteriaEmbedding",
    "StudyFacility",
    "SyntheticPatient",
    "TrialMatch",
    "ZipCentroid",
]
