"""Dependency-injection wiring for transport layers (routers, MCP server).

Conventions:
- Repository and client factories are private (`_get_*_repository`, `_get_*_client`) and are
  composed only into Service factories within this module.
- Only Service factories and their `Annotated[ServiceType, Depends(...)]` aliases (`*ServiceDep`)
  are imported by `app/routers/` and `app/mcp_server.py`.

Every repository factory takes `DbSessionDep`, so all repositories behind one request share a
single AsyncSession and therefore a single atomic transaction.

The external HTTP connection pool (`httpx.AsyncClient`) and the `AsyncOpenAI` client are owned by
`app.main.lifespan` and read from `app.state`; tests replace `_get_clinical_trials_client`,
`_get_llm_clinical_reasoner`, `_get_embedding_client` and `_get_census_gazetteer_client` via
`app.dependency_overrides`.
"""

from collections.abc import Callable
from typing import Annotated

import httpx
from fastapi import Depends, Header, Request
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.census_gazetteer_client import CensusGazetteerClient
from app.clients.clinical_trials import ClinicalTrialsClient
from app.clients.embedding_client import EmbeddingClient
from app.clients.llm_clinical_reasoner import LLMClinicalReasoner
from app.clients.redacting_openai_client import RedactingOpenAIClient
from app.core.config import Settings, get_settings
from app.core.database import get_db_session
from app.repositories.audit_log_repository import AuditLogRepository
from app.repositories.facility_repository import FacilityRepository
from app.repositories.match_review_repository import MatchReviewRepository
from app.repositories.study_criteria_embedding_repository import StudyCriteriaEmbeddingRepository
from app.repositories.study_repository import StudyRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.repositories.trial_match_repository import TrialMatchRepository
from app.repositories.zip_centroid_repository import ZipCentroidRepository
from app.schemas.actor_context import ActorContext
from app.services.audit_log_service import AuditLogService
from app.services.candidate_trial_service import CandidateTrialService
from app.services.cohort_screening_service import CohortScreeningService
from app.services.eligibility_service import EligibilityService
from app.services.facility_service import FacilityService
from app.services.match_review_service import MatchReviewService
from app.services.patient_search_service import PatientSearchService
from app.services.reference_data_service import ReferenceDataService
from app.services.study_service import StudyService
from app.services.study_site_service import StudySiteService
from app.services.synthetic_patient_service import SyntheticPatientService

# scope="function" commits/rolls back *before* the response is sent, so a failed commit
# surfaces to the client as an error instead of silently following an already-sent 2xx.
# This alias is the ONLY sanctioned way to obtain a session: FastAPI caches per (callable, scope),
# so a bare Depends(get_db_session) yields a second session/transaction in the same request.
# Enforced by evals/test_architecture_guardrails.py.
DbSessionDep = Annotated[AsyncSession, Depends(get_db_session, scope="function")]
SettingsDep = Annotated[Settings, Depends(get_settings)]


# --- Private factories (composed only into services below) -----------------------------------


def _get_http_client(request: Request) -> httpx.AsyncClient:
    return request.app.state.http_client


def _get_clinical_trials_client(
    http_client: Annotated[httpx.AsyncClient, Depends(_get_http_client)],
) -> ClinicalTrialsClient:
    return ClinicalTrialsClient(http_client)


def _get_census_gazetteer_client(
    http_client: Annotated[httpx.AsyncClient, Depends(_get_http_client)],
) -> CensusGazetteerClient:
    return CensusGazetteerClient(http_client)


def _get_openai_client(request: Request) -> AsyncOpenAI | None:
    # Absent when OPENAI_API_KEY is unset (and under ASGITransport, which skips lifespan).
    return getattr(request.app.state, "openai_client", None)


def _get_redacting_openai_client(
    openai_client: Annotated[AsyncOpenAI | None, Depends(_get_openai_client)],
) -> RedactingOpenAIClient | None:
    # The only wrapper the raw SDK client is ever handed to (US-5.1): every client that reaches
    # the AI provider is built on this, so nothing is sent unscrubbed.
    return RedactingOpenAIClient(openai_client) if openai_client is not None else None


def _get_llm_clinical_reasoner(
    gateway: Annotated[RedactingOpenAIClient | None, Depends(_get_redacting_openai_client)],
) -> LLMClinicalReasoner | None:
    return LLMClinicalReasoner(gateway) if gateway is not None else None


def _get_embedding_client(
    gateway: Annotated[RedactingOpenAIClient | None, Depends(_get_redacting_openai_client)],
) -> EmbeddingClient | None:
    return EmbeddingClient(gateway) if gateway is not None else None


def _get_study_repository(session: DbSessionDep) -> StudyRepository:
    return StudyRepository(session)


def _get_study_criteria_embedding_repository(
    session: DbSessionDep,
) -> StudyCriteriaEmbeddingRepository:
    return StudyCriteriaEmbeddingRepository(session)


def _get_facility_repository(session: DbSessionDep) -> FacilityRepository:
    return FacilityRepository(session)


def _get_audit_log_repository(session: DbSessionDep) -> AuditLogRepository:
    return AuditLogRepository(session)


def _get_match_review_repository(session: DbSessionDep) -> MatchReviewRepository:
    return MatchReviewRepository(session)


def _get_synthetic_patient_repository(session: DbSessionDep) -> SyntheticPatientRepository:
    return SyntheticPatientRepository(session)


def _get_trial_match_repository(session: DbSessionDep) -> TrialMatchRepository:
    return TrialMatchRepository(session)


def _get_zip_centroid_repository(session: DbSessionDep) -> ZipCentroidRepository:
    return ZipCentroidRepository(session)


# --- Public service factories & aliases (the only DI surface for transport layers) -----------


def get_study_service(
    clinical_trials_client: Annotated[ClinicalTrialsClient, Depends(_get_clinical_trials_client)],
    study_repository: Annotated[StudyRepository, Depends(_get_study_repository)],
    facility_repository: Annotated[FacilityRepository, Depends(_get_facility_repository)],
    audit_log_repository: Annotated[AuditLogRepository, Depends(_get_audit_log_repository)],
    embedding_repository: Annotated[
        StudyCriteriaEmbeddingRepository, Depends(_get_study_criteria_embedding_repository)
    ],
    embedding_client: Annotated[EmbeddingClient | None, Depends(_get_embedding_client)],
) -> StudyService:
    return StudyService(
        clinical_trials_client,
        study_repository,
        facility_repository,
        audit_log_repository,
        embedding_repository,
        embedding_client,
    )


def get_facility_service(
    facility_repository: Annotated[FacilityRepository, Depends(_get_facility_repository)],
) -> FacilityService:
    return FacilityService(facility_repository)


def get_audit_log_service(
    audit_log_repository: Annotated[AuditLogRepository, Depends(_get_audit_log_repository)],
) -> AuditLogService:
    return AuditLogService(audit_log_repository)


def get_synthetic_patient_service(
    synthetic_patient_repository: Annotated[
        SyntheticPatientRepository, Depends(_get_synthetic_patient_repository)
    ],
    audit_log_repository: Annotated[AuditLogRepository, Depends(_get_audit_log_repository)],
) -> SyntheticPatientService:
    return SyntheticPatientService(synthetic_patient_repository, audit_log_repository)


def get_eligibility_service(
    synthetic_patient_repository: Annotated[
        SyntheticPatientRepository, Depends(_get_synthetic_patient_repository)
    ],
    study_repository: Annotated[StudyRepository, Depends(_get_study_repository)],
    trial_match_repository: Annotated[TrialMatchRepository, Depends(_get_trial_match_repository)],
    audit_log_repository: Annotated[AuditLogRepository, Depends(_get_audit_log_repository)],
    reasoner: Annotated[LLMClinicalReasoner | None, Depends(_get_llm_clinical_reasoner)],
) -> EligibilityService:
    return EligibilityService(
        synthetic_patient_repository,
        study_repository,
        trial_match_repository,
        audit_log_repository,
        reasoner,
    )


def get_match_review_service(
    match_review_repository: Annotated[
        MatchReviewRepository, Depends(_get_match_review_repository)
    ],
    trial_match_repository: Annotated[TrialMatchRepository, Depends(_get_trial_match_repository)],
    audit_log_repository: Annotated[AuditLogRepository, Depends(_get_audit_log_repository)],
) -> MatchReviewService:
    return MatchReviewService(match_review_repository, trial_match_repository, audit_log_repository)


def get_cohort_screening_service(
    study_repository: Annotated[StudyRepository, Depends(_get_study_repository)],
    synthetic_patient_repository: Annotated[
        SyntheticPatientRepository, Depends(_get_synthetic_patient_repository)
    ],
    trial_match_repository: Annotated[TrialMatchRepository, Depends(_get_trial_match_repository)],
    study_criteria_embedding_repository: Annotated[
        StudyCriteriaEmbeddingRepository, Depends(_get_study_criteria_embedding_repository)
    ],
    zip_centroid_repository: Annotated[
        ZipCentroidRepository, Depends(_get_zip_centroid_repository)
    ],
    audit_log_repository: Annotated[AuditLogRepository, Depends(_get_audit_log_repository)],
    reasoner: Annotated[LLMClinicalReasoner | None, Depends(_get_llm_clinical_reasoner)],
    embedding_client: Annotated[EmbeddingClient | None, Depends(_get_embedding_client)],
) -> CohortScreeningService:
    return CohortScreeningService(
        study_repository,
        synthetic_patient_repository,
        trial_match_repository,
        study_criteria_embedding_repository,
        zip_centroid_repository,
        audit_log_repository,
        reasoner,
        embedding_client,
    )


def get_patient_search_service(
    synthetic_patient_repository: Annotated[
        SyntheticPatientRepository, Depends(_get_synthetic_patient_repository)
    ],
    study_repository: Annotated[StudyRepository, Depends(_get_study_repository)],
    trial_match_repository: Annotated[TrialMatchRepository, Depends(_get_trial_match_repository)],
    zip_centroid_repository: Annotated[
        ZipCentroidRepository, Depends(_get_zip_centroid_repository)
    ],
    audit_log_repository: Annotated[AuditLogRepository, Depends(_get_audit_log_repository)],
    reasoner: Annotated[LLMClinicalReasoner | None, Depends(_get_llm_clinical_reasoner)],
    embedding_client: Annotated[EmbeddingClient | None, Depends(_get_embedding_client)],
) -> PatientSearchService:
    return PatientSearchService(
        synthetic_patient_repository,
        study_repository,
        trial_match_repository,
        zip_centroid_repository,
        audit_log_repository,
        reasoner,
        embedding_client,
    )


def get_candidate_trial_service(
    synthetic_patient_repository: Annotated[
        SyntheticPatientRepository, Depends(_get_synthetic_patient_repository)
    ],
    study_repository: Annotated[StudyRepository, Depends(_get_study_repository)],
    embedding_client: Annotated[EmbeddingClient | None, Depends(_get_embedding_client)],
) -> CandidateTrialService:
    return CandidateTrialService(synthetic_patient_repository, study_repository, embedding_client)


def get_study_site_service(
    study_repository: Annotated[StudyRepository, Depends(_get_study_repository)],
    synthetic_patient_repository: Annotated[
        SyntheticPatientRepository, Depends(_get_synthetic_patient_repository)
    ],
    zip_centroid_repository: Annotated[
        ZipCentroidRepository, Depends(_get_zip_centroid_repository)
    ],
) -> StudySiteService:
    return StudySiteService(study_repository, synthetic_patient_repository, zip_centroid_repository)


def get_reference_data_service(
    census_gazetteer_client: Annotated[
        CensusGazetteerClient, Depends(_get_census_gazetteer_client)
    ],
    zip_centroid_repository: Annotated[
        ZipCentroidRepository, Depends(_get_zip_centroid_repository)
    ],
) -> ReferenceDataService:
    return ReferenceDataService(census_gazetteer_client, zip_centroid_repository)


StudyServiceDep = Annotated[StudyService, Depends(get_study_service)]
FacilityServiceDep = Annotated[FacilityService, Depends(get_facility_service)]
AuditLogServiceDep = Annotated[AuditLogService, Depends(get_audit_log_service)]
SyntheticPatientServiceDep = Annotated[
    SyntheticPatientService, Depends(get_synthetic_patient_service)
]
EligibilityServiceDep = Annotated[EligibilityService, Depends(get_eligibility_service)]
MatchReviewServiceDep = Annotated[MatchReviewService, Depends(get_match_review_service)]
CohortScreeningServiceDep = Annotated[CohortScreeningService, Depends(get_cohort_screening_service)]
PatientSearchServiceDep = Annotated[PatientSearchService, Depends(get_patient_search_service)]
CandidateTrialServiceDep = Annotated[CandidateTrialService, Depends(get_candidate_trial_service)]
StudySiteServiceDep = Annotated[StudySiteService, Depends(get_study_site_service)]
ReferenceDataServiceDep = Annotated[ReferenceDataService, Depends(get_reference_data_service)]


# --- Request actor (who is writing, for the audit ledger) -------------------------------------

_DEFAULT_ACTOR_ID = "system"

# Lengths mirror audit_logs.actor_id / actor_role: oversized headers are a 422, not a DB error.
_ActorIdHeader = Annotated[str, Header(alias="X-Actor-ID", min_length=1, max_length=100)]
_ActorRoleHeader = Annotated[str, Header(alias="X-Actor-Role", min_length=1, max_length=50)]


def _actor_context_dependency(default_role: str) -> Callable[..., ActorContext]:
    """One header contract for unattended write endpoints (ingestion, seeding).

    Only the default role varies; a missing `X-Actor-ID` is attributed to `system`.
    """

    def _get_actor_context(
        actor_id: _ActorIdHeader = _DEFAULT_ACTOR_ID,
        actor_role: _ActorRoleHeader = default_role,
    ) -> ActorContext:
        return ActorContext(actor_id=actor_id, actor_role=actor_role)

    return _get_actor_context


def _get_clinical_actor_context(
    actor_id: _ActorIdHeader,
    actor_role: _ActorRoleHeader = "COORDINATOR",
) -> ActorContext:
    # Clinical actions must be attributable to a person (21 CFR Part 11 audit trails): a missing
    # X-Actor-ID is a 422, never "system". Real authentication will replace these headers.
    return ActorContext(actor_id=actor_id, actor_role=actor_role)


IngestionActorContextDep = Annotated[
    ActorContext, Depends(_actor_context_dependency("INGESTION_SERVICE"))
]
SeedActorContextDep = Annotated[ActorContext, Depends(_actor_context_dependency("SEED_SERVICE"))]
ClinicalActorContextDep = Annotated[ActorContext, Depends(_get_clinical_actor_context)]
