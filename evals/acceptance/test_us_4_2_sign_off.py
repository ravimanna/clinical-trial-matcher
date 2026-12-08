"""US-4.2 Clinician Sign-Off on Every AI Recommendation: acceptance tests (black-box, HTTP only).

Contract (docs/user-stories.md, US-4.2, and the tester's agreed reading of what it leaves open):
- `POST /api/v1/eligibility/matches/{match_id}/reviews` with `decision` (`ACCEPTED`/`REJECTED`),
  `reason` and the `evaluated_at` the reviewer saw → `201` with the review
  (`id`, `match_id`, `decision`, `reason`, `reviewer_id`, `reviewer_role`, `reviewed_at`,
  `evaluated_at`). `X-Actor-ID` is required; only `PHYSICIAN` and `COORDINATOR` may review.
- `GET .../reviews` returns the history as the standard page envelope, newest first.
- Every match surface reports `review_status`; the match detail also carries `latest_review`
  (the review object above, or null while pending). A rejection is signalled by `review_status`
  alone: the AI's `overall_status` is never changed.
- Errors: unknown match `404`; missing actor or a missing/blank reason `422`; non-clinical role
  `403 REVIEWER_ROLE_NOT_PERMITTED`; superseded evaluation `400 MATCH_RE_EVALUATED_SINCE_REVIEW`;
  accepting a stale match `400 MATCH_STALE`. Audited as `MATCH_REVIEWED`.

Every test names the acceptance criterion it traces to. All are red until US-4.2 is built, except
`test_unreviewed_match_is_pending_review_on_every_surface`, a regression guard that is green today
because every surface already reports pending (D-10).
"""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import _get_embedding_client, _get_llm_clinical_reasoner
from evals.helpers import (
    FEMALE_STUDY_NCT_ID,
    ApiClientFactory,
    assert_problem,
    core_patient,
    seed_eligibility_fixtures,
)
from evals.openai_fakes import (
    ELIGIBLE_PAYLOAD,
    MISSING_LVEF_PAYLOAD,
    PatientKeyedChatTransport,
    chat_completion_response,
    fake_reasoner,
)

ELIGIBILITY_URL = "/api/v1/eligibility"
EVALUATE_URL = f"{ELIGIBILITY_URL}/evaluate"
MATCHES_URL = f"{ELIGIBILITY_URL}/matches"
SCREENINGS_URL = f"{ELIGIBILITY_URL}/cohort-screenings"
SEARCHES_URL = f"{ELIGIBILITY_URL}/patient-searches"
AUDIT_LOGS_URL = "/api/v1/audit-logs"
SEED_URL = "/api/v1/patients/seed"

EVALUATOR = {"X-Actor-ID": "coordinator-7"}
PHYSICIAN = {"X-Actor-ID": "dr-synthetic", "X-Actor-Role": "PHYSICIAN"}
COORDINATOR = {"X-Actor-ID": "coordinator-9", "X-Actor-Role": "COORDINATOR"}
RECRUITER = {"X-Actor-ID": "recruiter-3", "X-Actor-Role": "RECRUITER"}

REVIEW_KEYS = {
    "id",
    "match_id",
    "decision",
    "reason",
    "reviewer_id",
    "reviewer_role",
    "reviewed_at",
    "evaluated_at",
}
# What the AI said: no review may change any of it.
AI_OUTPUT_KEYS = (
    "overall_status",
    "clause_evaluations",
    "missing_information_flags",
    "summary_rationale",
    "model_reported_confidence",
    "llm_model",
    "evaluated_at",
)


# --- Arrangement ------------------------------------------------------------------------------


@pytest.fixture
async def api(
    db_session: AsyncSession, api_client: ApiClientFactory
) -> AsyncIterator[httpx.AsyncClient]:
    """The real stack over the seeded core patients and studies, with a fake model.

    SYNTH-PT-002 is POTENTIALLY_ELIGIBLE with a missing-LVEF flag; every other patient that
    reaches the model is ELIGIBLE. No embeddings, so batch surfaces need no vector setup.
    """
    await seed_eligibility_fixtures(db_session)
    transport = PatientKeyedChatTransport(
        {"SYNTH-PT-002": chat_completion_response(MISSING_LVEF_PAYLOAD)},
        default=ELIGIBLE_PAYLOAD,
    )
    overrides = {
        _get_llm_clinical_reasoner: lambda: fake_reasoner(transport),
        _get_embedding_client: lambda: None,
    }
    async with api_client(overrides) as client:
        yield client


async def _evaluate(api: httpx.AsyncClient, patient_id: str = "SYNTH-PT-001") -> dict[str, Any]:
    response = await api.post(
        EVALUATE_URL,
        json={"patient_id": patient_id, "nct_id": FEMALE_STUDY_NCT_ID},
        headers=EVALUATOR,
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _review(
    api: httpx.AsyncClient,
    seen: dict[str, Any],
    decision: str = "ACCEPTED",
    *,
    reason: str | None = "Chart and protocol checked against the cited clauses.",
    headers: dict[str, str] = PHYSICIAN,
) -> httpx.Response:
    """Review the match as the reviewer saw it (`seen` is the match body they opened)."""
    body: dict[str, Any] = {"decision": decision, "evaluated_at": seen["evaluated_at"]}
    if reason is not None:
        body["reason"] = reason
    return await api.post(f"{MATCHES_URL}/{seen['id']}/reviews", json=body, headers=headers)


async def _detail(api: httpx.AsyncClient, match_id: str) -> dict[str, Any]:
    response = await api.get(f"{MATCHES_URL}/{match_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def _history(api: httpx.AsyncClient, match_id: str) -> dict[str, Any]:
    response = await api.get(f"{MATCHES_URL}/{match_id}/reviews")
    assert response.status_code == 200, response.text
    return response.json()


async def _review_audit_entries(api: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await api.get(AUDIT_LOGS_URL, params={"action": "MATCH_REVIEWED"})
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def _assert_nothing_saved(api: httpx.AsyncClient, match_id: str) -> None:
    assert (await _detail(api, match_id))["review_status"] == "PENDING_REVIEW"
    assert (await _history(api, match_id))["total"] == 0
    assert await _review_audit_entries(api) == []


async def _change_chart(api: httpx.AsyncClient, patient_id: str = "SYNTH-PT-001") -> None:
    """Re-seed the patient with one lab value changed, so matches evaluated earlier are stale."""
    patient = core_patient(patient_id).model_dump(mode="json")
    patient["lab_results"][0]["value"] += 0.1
    response = await api.post(SEED_URL, json={"patients": [patient]})
    assert response.status_code == 200, response.text


# --- Surfaces where a result appears ----------------------------------------------------------

Surface = Callable[[httpx.AsyncClient, dict[str, Any]], Awaitable[dict[str, Any]]]


async def _on_detail(api: httpx.AsyncClient, match: dict[str, Any]) -> dict[str, Any]:
    return await _detail(api, match["id"])


async def _on_list(api: httpx.AsyncClient, match: dict[str, Any]) -> dict[str, Any]:
    response = await api.get(
        MATCHES_URL, params={"patient_id": match["patient_id"], "nct_id": match["nct_id"]}
    )
    assert response.status_code == 200, response.text
    (item,) = response.json()["items"]
    return item


async def _on_cohort_shortlist(api: httpx.AsyncClient, match: dict[str, Any]) -> dict[str, Any]:
    response = await api.post(
        SCREENINGS_URL, json={"nct_id": match["nct_id"], "max_candidates": 4}, headers=RECRUITER
    )
    assert response.status_code == 200, response.text
    (entry,) = [e for e in response.json()["shortlist"] if e["patient_id"] == match["patient_id"]]
    return entry


async def _on_patient_search(api: httpx.AsyncClient, match: dict[str, Any]) -> dict[str, Any]:
    response = await api.post(
        SEARCHES_URL, json={"patient_id": match["patient_id"], "max_trials": 2}, headers=EVALUATOR
    )
    assert response.status_code == 200, response.text
    (result,) = [r for r in response.json()["results"] if r["nct_id"] == match["nct_id"]]
    return result


SURFACES = pytest.mark.parametrize(
    "surface",
    [_on_detail, _on_list, _on_cohort_shortlist, _on_patient_search],
    ids=["match-detail", "match-list", "cohort-shortlist", "patient-search"],
)


def _match_id_of(entry: dict[str, Any]) -> str:
    """Detail and list items carry `id`; batch entries carry `match_id`."""
    return entry["match_id"] if "match_id" in entry else entry["id"]


# --- Tests ------------------------------------------------------------------------------------


# Criterion [Safety]: every recommendation without a review is shown as pending review wherever
# results appear. Regression guard: green before US-4.2, since every surface reports pending (D-10).
@SURFACES
async def test_unreviewed_match_is_pending_review_on_every_surface(
    api: httpx.AsyncClient, surface: Surface
) -> None:
    match = await _evaluate(api)

    entry = await surface(api, match)

    assert _match_id_of(entry) == match["id"]
    assert entry["review_status"] == "PENDING_REVIEW"


# Criterion [Safety]: given a recommendation has been reviewed, every place results appear shows
# the review's decision instead. A match reused by a batch keeps its review.
@SURFACES
@pytest.mark.parametrize("decision", ["ACCEPTED", "REJECTED"])
async def test_reviewed_match_shows_its_decision_on_every_surface(
    api: httpx.AsyncClient, surface: Surface, decision: str
) -> None:
    match = await _evaluate(api)
    assert (await _review(api, match, decision)).status_code == 201

    entry = await surface(api, match)

    # Same match id: the batch reused the reviewed evaluation rather than replacing it.
    assert _match_id_of(entry) == match["id"]
    assert entry["review_status"] == decision
    assert entry["overall_status"] == "ELIGIBLE"


# Criterion: given a pending result, when an identified reviewer accepts or rejects it with a
# reason, the decision is recorded and the result shows it with who decided and when.
# (Both clinical roles may review: the allowed side of the [Security] role criterion.)
@pytest.mark.parametrize("decision", ["ACCEPTED", "REJECTED"])
@pytest.mark.parametrize("reviewer", [PHYSICIAN, COORDINATOR], ids=["physician", "coordinator"])
async def test_reviewer_can_accept_or_reject_with_a_reason(
    api: httpx.AsyncClient, decision: str, reviewer: dict[str, str]
) -> None:
    match = await _evaluate(api)
    reason = f"{decision.title()} after checking the LVEF and HER2 evidence."

    response = await _review(api, match, decision, reason=reason, headers=reviewer)

    assert response.status_code == 201, response.text
    review = response.json()
    assert set(review) == REVIEW_KEYS
    assert (review["match_id"], review["decision"], review["reason"]) == (
        match["id"],
        decision,
        reason,
    )
    assert (review["reviewer_id"], review["reviewer_role"]) == (
        reviewer["X-Actor-ID"],
        reviewer["X-Actor-Role"],
    )
    assert review["evaluated_at"] == match["evaluated_at"]
    reviewed_at = datetime.fromisoformat(review["reviewed_at"])
    assert reviewed_at.tzinfo is not None
    assert reviewed_at >= datetime.fromisoformat(match["evaluated_at"])
    detail = await _detail(api, match["id"])
    assert detail["review_status"] == decision
    assert detail["latest_review"] == review


# Criterion [Compliance]: a review without an identified reviewer or without a reason is refused,
# and nothing is saved.
@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        ({"X-Actor-Role": "PHYSICIAN"}, "Checked."),
        (PHYSICIAN, None),
        (PHYSICIAN, ""),
        (PHYSICIAN, "   "),
    ],
    ids=["no-actor-id", "no-reason", "empty-reason", "blank-reason"],
)
async def test_review_without_actor_or_reason_is_422_and_writes_nothing(
    api: httpx.AsyncClient, headers: dict[str, str], reason: str | None
) -> None:
    match = await _evaluate(api)

    response = await _review(api, match, reason=reason, headers=headers)

    assert_problem(response, 422, "REQUEST_VALIDATION_ERROR")
    await _assert_nothing_saved(api, match["id"])


# Criterion [Security]: only clinical roles (physician or coordinator) may review; a review from
# any other role is refused, and nothing is saved.
@pytest.mark.parametrize("decision", ["ACCEPTED", "REJECTED"])
async def test_review_by_a_non_clinical_role_is_403_and_writes_nothing(
    api: httpx.AsyncClient, decision: str
) -> None:
    match = await _evaluate(api)

    response = await _review(api, match, decision, headers=RECRUITER)

    assert_problem(response, 403, "REVIEWER_ROLE_NOT_PERMITTED")
    await _assert_nothing_saved(api, match["id"])


# Criterion [Safety]: a rejection records that the reviewer disagrees, with their reason; it never
# creates or substitutes a verdict, and a rejected result is never presented as eligible for
# referral (signalled by review_status REJECTED; every surface: see the parametrised test above).
async def test_rejection_keeps_the_ai_verdict_and_is_never_shown_as_eligible(
    api: httpx.AsyncClient,
) -> None:
    match = await _evaluate(api)
    reason = "Echo report is from another admission; LVEF not established."

    response = await _review(api, match, "REJECTED", reason=reason)

    assert response.status_code == 201, response.text
    detail = await _detail(api, match["id"])
    assert detail["overall_status"] == "ELIGIBLE"  # the AI's verdict, labelled, not replaced
    assert detail["review_status"] == "REJECTED"
    assert (detail["latest_review"]["decision"], detail["latest_review"]["reason"]) == (
        "REJECTED",
        reason,
    )


# Criterion [Safety]: a review never changes the AI's verdict, clauses or missing-workup flags;
# the record always shows both what the AI said and what the human decided.
@pytest.mark.parametrize("decision", ["ACCEPTED", "REJECTED"])
async def test_review_never_changes_the_ai_verdict(api: httpx.AsyncClient, decision: str) -> None:
    match = await _evaluate(api, "SYNTH-PT-002")  # POTENTIALLY_ELIGIBLE, LVEF flagged
    before = await _detail(api, match["id"])

    response = await _review(api, match, decision)

    assert response.status_code == 201, response.text
    after = await _detail(api, match["id"])
    assert {k: after[k] for k in AI_OUTPUT_KEYS} == {k: before[k] for k in AI_OUTPUT_KEYS}
    assert after["overall_status"] == "POTENTIALLY_ELIGIBLE"
    assert after["missing_information_flags"] == before["missing_information_flags"] != []
    assert (after["review_status"], after["latest_review"]["decision"]) == (decision, decision)
    evaluations = await api.get(AUDIT_LOGS_URL, params={"action": "MATCH_EVALUATED"})
    assert evaluations.json()["total"] == 1  # the review re-ran nothing


# Criterion [Safety]: a review applies only to the evaluation the reviewer saw; given the result
# was re-evaluated after the reviewer opened it, the review is refused.
@pytest.mark.parametrize("decision", ["ACCEPTED", "REJECTED"])
async def test_review_of_a_superseded_evaluation_is_refused(
    api: httpx.AsyncClient, decision: str
) -> None:
    seen = await _evaluate(api)
    current = await _evaluate(api)  # re-evaluated after the reviewer opened it
    assert current["id"] == seen["id"]  # one current result per pair (US-2.4)
    assert current["evaluated_at"] != seen["evaluated_at"]

    response = await _review(api, seen, decision)

    assert_problem(response, 400, "MATCH_RE_EVALUATED_SINCE_REVIEW")
    await _assert_nothing_saved(api, seen["id"])


# Criterion [Safety]: given a result is stale (its chart or trial changed since it was evaluated),
# it cannot be accepted until it is re-evaluated.
async def test_stale_match_cannot_be_accepted(api: httpx.AsyncClient) -> None:
    match = await _evaluate(api)
    await _change_chart(api)
    seen = await _detail(api, match["id"])
    assert seen["is_stale"] is True  # arrangement check: the chart change made it stale

    response = await _review(api, seen, "ACCEPTED")

    assert_problem(response, 400, "MATCH_STALE")
    await _assert_nothing_saved(api, match["id"])
    # Once re-evaluated against the current chart, it can be accepted.
    fresh = await _evaluate(api)
    assert fresh["is_stale"] is False
    assert (await _review(api, fresh, "ACCEPTED")).status_code == 201


# Criterion: given a reviewed result is re-evaluated, it returns to pending review, and its earlier
# reviews stay in its history.
async def test_re_evaluation_returns_the_match_to_pending_review(api: httpx.AsyncClient) -> None:
    match = await _evaluate(api)
    accepted = await _review(api, match, "ACCEPTED")
    assert accepted.status_code == 201, accepted.text

    re_evaluated = await _evaluate(api)

    assert re_evaluated["id"] == match["id"]
    assert re_evaluated["review_status"] == "PENDING_REVIEW"
    detail = await _detail(api, match["id"])
    assert (detail["review_status"], detail["latest_review"]) == ("PENDING_REVIEW", None)
    history = await _history(api, match["id"])
    assert history["total"] == 1
    assert history["items"] == [accepted.json()]


# Criterion [Compliance]: reviews are only ever added, never edited or deleted. A later review
# supersedes an earlier one, and the full history is visible. Each review is audited together
# with the review itself.
async def test_every_review_is_audited_and_history_is_kept(api: httpx.AsyncClient) -> None:
    match = await _evaluate(api)
    rejected = await _review(api, match, "REJECTED", reason="ECOG not documented this month.")
    accepted = await _review(
        api, match, "ACCEPTED", reason="ECOG 1 confirmed in clinic today.", headers=COORDINATOR
    )
    assert (rejected.status_code, accepted.status_code) == (201, 201)

    history = await _history(api, match["id"])

    assert (history["total"], history["limit"], history["offset"]) == (2, 20, 0)
    assert history["items"] == [accepted.json(), rejected.json()]  # newest first
    detail = await _detail(api, match["id"])
    assert detail["review_status"] == "ACCEPTED"  # the later review supersedes
    assert detail["latest_review"] == accepted.json()
    entries = await _review_audit_entries(api)
    assert [(e["actor_id"], e["actor_role"]) for e in entries] == [
        (COORDINATOR["X-Actor-ID"], "COORDINATOR"),
        (PHYSICIAN["X-Actor-ID"], "PHYSICIAN"),
    ]
    assert all(e["integrity_verified"] for e in entries)
    # No way to edit or delete a review through the API.
    reviews_url = f"{MATCHES_URL}/{match['id']}/reviews"
    review_url = f"{reviews_url}/{rejected.json()['id']}"
    attempts = [
        await api.delete(reviews_url, headers=PHYSICIAN),
        await api.put(reviews_url, json={"decision": "ACCEPTED"}, headers=PHYSICIAN),
        await api.delete(review_url, headers=PHYSICIAN),
        await api.put(review_url, json={"decision": "ACCEPTED"}, headers=PHYSICIAN),
        await api.patch(review_url, json={"reason": "edited"}, headers=PHYSICIAN),
    ]
    assert {r.status_code for r in attempts} <= {404, 405}
    assert (await _history(api, match["id"]))["items"] == history["items"]


# Criterion: a review of a result that does not exist is reported as not found.
async def test_review_of_unknown_match_is_404(api: httpx.AsyncClient) -> None:
    missing = {"id": str(uuid.uuid4()), "evaluated_at": "2026-12-08T09:00:00+00:00"}

    response = await _review(api, missing)

    assert_problem(response, 404, "RESOURCE_NOT_FOUND")
    assert await _review_audit_entries(api) == []
