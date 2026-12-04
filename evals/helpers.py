"""Assertion and query helpers shared across evals."""

import itertools
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.ingestion import NormalizedFacilityLocation, NormalizedStudy
from app.schemas.synthetic_patient import (
    SyntheticPatientSeedItem,
    SyntheticPatientSeedRequest,
    SyntheticPatientUpsertInput,
)

# Signature of the `api_client` fixture in conftest.py.
ApiClientFactory = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]

# The 10 pinned reference patients (SYNTH-PT-001..010) that the HTTP and service tests seed.
CORE_SCENARIOS_FIXTURE = (
    Path(__file__).resolve().parents[1] / "app" / "data" / "synthetic_core_scenarios.json"
)

# The suite drops and recreates its database, so only an obviously disposable name is allowed.
SAFE_TEST_DATABASE = re.compile(r"[a-z0-9_]+_test")


def is_disposable_test_database(name: str | None) -> bool:
    return SAFE_TEST_DATABASE.fullmatch(name or "") is not None


def stepping_clock(
    start: datetime, step: timedelta = timedelta(minutes=1)
) -> Callable[[], datetime]:
    """A clock returning start, start + step, ... on successive calls (e.g. the audit ledger)."""
    calls = itertools.count()
    return lambda: start + step * next(calls)


PROBLEM_DETAILS_KEYS = frozenset({"type", "title", "status", "error_code", "detail", "request_id"})


async def count_rows(session: AsyncSession, model: type[Any]) -> int:
    return await session.scalar(select(func.count()).select_from(model)) or 0


def assert_problem(response: httpx.Response, status: int, error_code: str) -> dict[str, Any]:
    """Assert an RFC 7807 ProblemDetails response and return its body for further checks."""
    body = response.json()
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert set(body) == PROBLEM_DETAILS_KEYS
    assert (body["status"], body["error_code"]) == (status, error_code)
    assert body["request_id"]
    return body


def load_core_scenarios() -> SyntheticPatientSeedRequest:
    """The 10 pinned reference patients, parsed fresh on every call."""
    return SyntheticPatientSeedRequest.model_validate_json(CORE_SCENARIOS_FIXTURE.read_bytes())


def core_patient(patient_id: str) -> SyntheticPatientSeedItem:
    """One pinned reference patient by ID (e.g. SYNTH-PT-001: 54, female, HER2+)."""
    [item] = [p for p in load_core_scenarios().patients if p.patient_id == patient_id]
    return item


def facility_location(
    name: str,
    city: str | None = "Boston",
    state: str | None = "Massachusetts",
    country: str | None = "United States",
    **fields: Any,
) -> NormalizedFacilityLocation:
    """A normalized registry site; extra `fields` set geo or site details."""
    return NormalizedFacilityLocation(
        facility_name=name, city=city, state=state, country=country, **fields
    )


async def audit_actors(session: AsyncSession) -> list[tuple[str, str]]:
    """(actor_id, actor_role) of every audit entry, in the order they were written."""
    from app.models import AuditLog  # deferred: see seed_eligibility_fixtures

    rows = await session.execute(
        select(AuditLog.actor_id, AuditLog.actor_role).order_by(AuditLog.sequence)
    )
    return [(row.actor_id, row.actor_role) for row in rows]


# --- Eligibility arrangement (US-2.4) ---------------------------------------------------------

# Recruiting, female-only, ages 18-75: SYNTH-PT-001/002 pass the pre-filter, SYNTH-PT-006 (male)
# fails it with SEX_MISMATCH only. The all-comers study admits every adult core patient.
FEMALE_STUDY_NCT_ID = "NCT09990001"
ALL_COMERS_STUDY_NCT_ID = "NCT09990002"
SYNTHETIC_CRITERIA = (
    "Inclusion Criteria:\n* HER2-positive breast cancer\n* ECOG 0-1\n* LVEF >= 50%\n\n"
    "Exclusion Criteria:\n* Active CNS metastases"
)


def eligibility_study(nct_id: str, **overrides: Any) -> NormalizedStudy:
    fields: dict[str, Any] = {
        "nct_id": nct_id,
        "brief_title": f"Synthetic Study {nct_id}",
        "overall_status": "RECRUITING",
        "conditions": ["HER2-positive Breast Cancer"],
        "eligibility_criteria_raw": SYNTHETIC_CRITERIA,
        "sex": "FEMALE",
        "min_age_years": 18,
        "max_age_years": 75,
    }
    return NormalizedStudy(**(fields | overrides))


async def seed_eligibility_fixtures(session: AsyncSession) -> None:
    """Seed the 10 core patients and two site-less studies, then commit the arrangement."""
    # Imported here, not at module top: conftest imports this module before it pins the test
    # environment, and app.repositories transitively creates the database engine.
    from app.repositories import StudyRepository, SyntheticPatientRepository

    patients = SyntheticPatientRepository(session)
    for item in load_core_scenarios().patients:
        await patients.upsert_patient(
            SyntheticPatientUpsertInput.model_validate(item.model_dump(mode="json"))
        )
    studies = StudyRepository(session)
    await studies.upsert_study(eligibility_study(FEMALE_STUDY_NCT_ID), facilities_by_key={})
    await studies.upsert_study(
        eligibility_study(ALL_COMERS_STUDY_NCT_ID, sex="ALL"), facilities_by_key={}
    )
    await session.commit()
