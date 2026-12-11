"""US-5.2a Point-of-Care Streamlit Workbench, Patient Search: acceptance tests (black-box).

The page is driven headlessly through the developer's `workbench` fixture, a Streamlit `AppTest`
of `ui/workbench.py` whose API calls reach the in-process app on the test database. Data are
arranged, and the audit ledger read, through the HTTP API only. Every test names the acceptance
criterion it traces to. The criteria, the contract and the tester's readings are in
docs/user-stories.md, US-5.2a: see its Acceptance tests block.
"""

import asyncio
import re
import socket
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import httpx
import pytest

from evals.ctgov_fakes import (
    ScriptedTransport,
    ctgov_location,
    ctgov_page,
    ctgov_study,
    fake_ctgov_provider,
)
from evals.helpers import SYNTHETIC_CRITERIA, ApiClientFactory, core_patient
from evals.openai_fakes import (
    CNS_CLAUSE,
    ECOG_CLAUSE,
    ELIGIBLE_PAYLOAD,
    LVEF_CRITERION,
    LVEF_FLAG,
    MISSING_LVEF_PAYLOAD,
    EmbeddingTransport,
    TrialKeyedChatTransport,
    assessment_payload,
    chat_completion_response,
    clause_payload,
    fake_openai_provider,
    openai_error_response,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PAGE = PROJECT_ROOT / "ui" / "workbench.py"
RUN_TIMEOUT = 60  # seconds; generous for CI, far below anything a faked search needs

PATIENTS_URL = "/api/v1/patients"
SEED_URL = f"{PATIENTS_URL}/seed"
INGEST_URL = "/api/v1/studies/ingest"
SEARCHES_URL = "/api/v1/eligibility/patient-searches"
EVALUATE_URL = "/api/v1/eligibility/evaluate"
MATCHES_URL = "/api/v1/eligibility/matches"
AUDIT_LOGS_URL = "/api/v1/audit-logs"

PATIENT_ID = "SYNTH-PT-001"  # 54, female, HER2+, lives at 02115 (42.3376, -71.1046)
PATIENT_LOCATION_VALUES = ("02115", "42.3376", "-71.1046")
UNLOCATED_PATIENT_ID = "SYNTH-PT-951"
EVALUATOR = {"X-Actor-ID": "coordinator-7", "X-Actor-Role": "COORDINATOR"}
PHYSICIAN = {"X-Actor-ID": "dr-synthetic", "X-Actor-Role": "PHYSICIAN"}

# Contract wording.
DEMO_USERS = ["Demo Coordinator", "Demo Physician"]
COLUMNS = [
    "NCT ID",
    "Title",
    "Verdict",
    "Missing workup",
    "Nearest recruiting sites (straight-line miles)",
    "Review status",
]
SITES_COLUMN = COLUMNS[4]
PASSED, EVALUATED, NOT_EVALUATED, INELIGIBLE, FAILED = (
    "Passed hard rules",
    "Evaluated",
    "Not yet evaluated",
    "Ineligible (not listed)",
    "Failed",
)
PENDING, ACCEPTED, REJECTED = (
    "Pending clinician review",
    "Accepted by clinician",
    "Rejected by clinician",
)
NOTICE = "Synthetic data only, not for clinical use. Demo identities are not authenticated."
UNREACHABLE = "The matching service could not be reached."
EMPTY_REGISTRY = "No patients in the registry."
LOCATION_UNKNOWN = "Patient location unknown"

# Trials, most relevant to SYNTH-PT-001 first. Every trial carries the synthetic HER2 breast
# criteria; each extra keyword condition moves it further from the patient's chart (the keyword
# embedding fake), so relevance is HER2_BREAST > BREAST_* > MIXED.
HER2_BREAST = "NCT09995201"
BREAST_A = "NCT09995202"
BREAST_B = "NCT09995203"
MIXED = "NCT09995204"
MALE_ONLY = "NCT09995205"  # fails the hard rules for a female patient
RELEVANCE_CONDITIONS = {
    HER2_BREAST: ["HER2-positive Breast Cancer"],
    BREAST_A: ["HER2-positive Breast Cancer", "Colorectal Cancer"],
    BREAST_B: ["HER2-positive Breast Cancer", "Colorectal Cancer"],
    MIXED: ["HER2-positive Breast Cancer", "Colorectal Cancer", "Leukemia", "Prostate Cancer"],
    MALE_ONLY: ["HER2-positive Breast Cancer"],
}

# Sites around SYNTH-PT-001 (Boston, 02115): about 1 and 36 straight-line miles away.
NEAR_SITE = "Synthetic Brookline Site"
FAR_SITE = "Synthetic Worcester Site"
UNPLACED_SITE = "Synthetic Unplaced Site"

INELIGIBLE_PAYLOAD = assessment_payload(
    "INELIGIBLE",
    [
        clause_payload("SATISFIED"),
        ECOG_CLAUSE,
        clause_payload("SATISFIED", criterion_id="I3", criterion_text=LVEF_CRITERION),
        CNS_CLAUSE | {"status": "VIOLATED", "patient_evidence": "imaging: active brain mets"},
    ],
)
REFUSED_BY_MODEL = openai_error_response(400, "invalid_request_error", "Synthetic refusal.")

Workbench = Callable[..., Any]  # the developer's fixture: workbench(overrides) -> AppTest
Page = Any  # streamlit.testing.v1.AppTest


# --- Arrangement through the API ------------------------------------------------------------


def _site(name: str, **fields: Any) -> dict[str, Any]:
    return ctgov_location(name, status="RECRUITING", **fields)


NEAR = _site(NEAR_SITE, city="Brookline", geoPoint={"lat": 42.3318, "lon": -71.1212})
FAR = _site(FAR_SITE, city="Worcester", geoPoint={"lat": 42.2626, "lon": -71.8023})
UNPLACED = _site(UNPLACED_SITE, city=None, state=None)


def _trial(
    nct_id: str, *, locations: list[dict[str, Any]] | None = None, sex: str = "FEMALE"
) -> dict[str, Any]:
    """A recruiting registry trial with the synthetic criteria the payloads answer."""
    study = ctgov_study(
        nct_id, locations=locations, eligibilityCriteria=SYNTHETIC_CRITERIA, sex=sex
    )
    study["protocolSection"]["conditionsModule"]["conditions"] = RELEVANCE_CONDITIONS[nct_id]
    return study


def _chart(patient_id: str = PATIENT_ID, **changes: Any) -> dict[str, Any]:
    """SYNTH-PT-001's chart under another ID, with `changes` applied."""
    return core_patient(PATIENT_ID).model_dump(mode="json") | {"patient_id": patient_id} | changes


async def _arrange(
    api_client: ApiClientFactory,
    *,
    patients: Iterable[dict[str, Any]] = (),
    trials: Iterable[dict[str, Any]] = (),
) -> None:
    """Seed the patients and ingest the trials through the API, committed before the page runs."""
    trials = list(trials)
    overrides = fake_openai_provider(embeddings=EmbeddingTransport())
    if trials:
        overrides |= fake_ctgov_provider(ScriptedTransport(ctgov_page(*trials)))
    async with api_client(overrides) as api:
        patients = list(patients)
        if patients:
            seeded = await api.post(SEED_URL, json={"patients": patients})
            assert seeded.status_code == 200, seeded.text
        if trials:
            ingested = await api.post(INGEST_URL, json={})
            assert ingested.status_code == 200, ingested.text


def _provider(
    answers: dict[str, httpx.Response] | None = None,
    default: dict[str, Any] | None = ELIGIBLE_PAYLOAD,
) -> dict[Callable[..., Any], Callable[[], Any]]:
    """The fake model, answering by trial, and the keyword embedding fake."""
    chat = TrialKeyedChatTransport(answers, default=default)
    return fake_openai_provider(chat=chat, embeddings=EmbeddingTransport())


def _answer(payload: dict[str, Any]) -> httpx.Response:
    return chat_completion_response(payload)


async def _audit_actors(api_client: ApiClientFactory, action: str) -> set[tuple[str, str]]:
    async with api_client() as api:
        response = await api.get(AUDIT_LOGS_URL, params={"action": action})
    assert response.status_code == 200, response.text
    return {(item["actor_id"], item["actor_role"]) for item in response.json()["items"]}


async def _openapi(api_client: ApiClientFactory) -> dict[str, Any]:
    async with api_client() as api:
        response = await api.get("/openapi.json")
    assert response.status_code == 200, response.text
    return response.json()


def _resolve(openapi: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if ref is None:
        return schema
    return openapi["components"]["schemas"][ref.rsplit("/", 1)[-1]]


# --- Driving the page -----------------------------------------------------------------------


async def _run(page: Page) -> Page:
    """Run the script off the event loop, so the loop stays free to serve the in-process app."""
    await asyncio.to_thread(page.run, timeout=RUN_TIMEOUT)
    return page


async def _open(workbench: Workbench, overrides: dict[Any, Any] | None = None) -> Page:
    return await _run(workbench(overrides or _provider()))


def _set_number(page: Page, key: str, value: float) -> None:
    widget = page.number_input(key=key)
    widget.set_value(type(widget.value)(value))


async def _search(
    page: Page,
    patient_id: str = PATIENT_ID,
    *,
    max_trials: int | None = None,
    radius_miles: float | None = None,
    actor_index: int | None = None,
) -> Page:
    if actor_index is not None:
        page.selectbox(key="actor").select_index(actor_index)
    page.selectbox(key="patient").set_value(patient_id)
    if max_trials is not None:
        _set_number(page, "max_trials", max_trials)
    if radius_miles is not None:
        _set_number(page, "radius_miles", radius_miles)
    page.button(key="search").click()
    return await _run(page)


async def _open_and_search(
    workbench: Workbench, overrides: dict[Any, Any] | None = None, **search: Any
) -> Page:
    return await _search(await _open(workbench, overrides), **search)


# --- Reading the page -----------------------------------------------------------------------

_TEXT_ELEMENTS = (
    "title",
    "header",
    "subheader",
    "markdown",
    "caption",
    "text",
    "code",
    "json",
    "info",
    "warning",
    "error",
    "success",
    "exception",
    "toast",
)
_WIDGETS = ("selectbox", "number_input", "button", "radio", "multiselect", "checkbox", "toggle")


def _messages(page: Page) -> list[str]:
    """Every text element on the page (main area and sidebar), one string each."""
    texts: list[str] = []
    for kind in _TEXT_ELEMENTS:
        for element in getattr(page, kind, []):
            texts.append(str(element.value))
    return texts


def _metrics(page: Page) -> dict[str, str]:
    return {str(metric.label): str(metric.value) for metric in page.metric}


def _tables(page: Page) -> list[Any]:
    return [*page.table, *page.dataframe]


def _rows(page: Page) -> list[dict[str, Any]]:
    """The one results table, as row dicts in display order."""
    (table,) = _tables(page)
    frame = table.value
    assert list(frame.columns) == COLUMNS
    return [{str(k): v for k, v in row.items()} for row in frame.to_dict("records")]


def _row(page: Page, nct_id: str) -> dict[str, Any]:
    (row,) = [row for row in _rows(page) if row["NCT ID"] == nct_id]
    return row


def _page_text(page: Page, *, metric_labels: bool = True) -> str:
    """Everything a user can read on the page, as one string."""
    parts = _messages(page)
    for label, value in _metrics(page).items():
        parts += [label, value] if metric_labels else [value]
    for table in _tables(page):
        parts.append(table.value.to_csv())
    for kind in _WIDGETS:
        for widget in getattr(page, kind, []):
            parts.append(str(widget.label))
            parts += [str(option) for option in getattr(widget, "options", [])]
    return "\n".join(parts)


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def _open_unreachable(monkeypatch: pytest.MonkeyPatch) -> Page:
    """The page as deployed, pointed at an address where nothing listens."""
    from streamlit.testing.v1 import AppTest  # pyright: ignore[reportMissingImports]

    monkeypatch.setenv("API_BASE_URL", f"http://127.0.0.1:{_closed_port()}")
    return await _run(AppTest.from_file(str(PAGE), default_timeout=RUN_TIMEOUT))


def _failing_service() -> dict[Callable[..., Any], Callable[[], Any]]:
    """The search fails inside the app with a 500: the AI provider factory itself breaks.

    Uses only the dependency `fake_openai_provider` already replaces, so no app symbol is named.
    """

    def _broken() -> Any:
        raise RuntimeError("synthetic provider wiring failure")

    return dict.fromkeys(fake_openai_provider(), _broken)


# --- AC1: patient, number of trials and radius in; each result's essentials out --------------


# AC1: each result shows its trial, verdict, missing-workup items, nearest recruiting sites and
# review status, in the contract's columns.
async def test_each_result_shows_trial_verdict_missing_workup_sites_and_review_status(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(
        api_client,
        patients=[_chart()],
        trials=[_trial(HER2_BREAST, locations=[NEAR]), _trial(BREAST_A, locations=[NEAR])],
    )
    provider = _provider({BREAST_A: _answer(MISSING_LVEF_PAYLOAD)})

    page = await _open_and_search(workbench, provider, max_trials=2, radius_miles=10)

    assert not page.exception
    assert [row["NCT ID"] for row in _rows(page)] == [HER2_BREAST, BREAST_A]
    eligible, potential = _row(page, HER2_BREAST), _row(page, BREAST_A)
    assert eligible["Title"] == f"Synthetic Study {HER2_BREAST}"
    assert eligible["Verdict"] != potential["Verdict"]
    assert "POTENTIALLY" in str(potential["Verdict"]).upper()
    assert LVEF_FLAG in str(potential["Missing workup"])
    assert LVEF_FLAG not in str(eligible["Missing workup"])
    assert NEAR_SITE in str(eligible[SITES_COLUMN])
    assert {row["Review status"] for row in _rows(page)} == {PENDING}


# AC1: the patient picker offers every patient in the registry, past the API's first page, in the
# API's order (newest first).
async def test_patient_picker_lists_every_registry_patient(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    openapi = await _openapi(api_client)
    (limit,) = [
        _resolve(openapi, p["schema"])
        for p in openapi["paths"][PATIENTS_URL]["get"]["parameters"]
        if p["name"] == "limit"
    ]
    max_page = int(limit.get("maximum") or limit["anyOf"][0]["maximum"])
    ids = [f"SYNTH-PT-{n:03d}" for n in range(101, 101 + max_page + 1)]  # one more than a page
    seed_schema = openapi["paths"][SEED_URL]["post"]["requestBody"]["content"]["application/json"]
    batch = _resolve(openapi, seed_schema["schema"])["properties"]["patients"].get("maxItems")
    batch = batch or len(ids)
    for start in range(0, len(ids), batch):
        await _arrange(api_client, patients=[_chart(i) for i in ids[start : start + batch]])
    listed: list[str] = []
    async with api_client() as api:
        while len(listed) < len(ids):
            response = await api.get(
                PATIENTS_URL, params={"limit": max_page, "offset": len(listed)}
            )
            assert response.status_code == 200, response.text
            listed += [item["patient_id"] for item in response.json()["items"]]

    page = await _open(workbench)

    assert page.selectbox(key="patient").options == listed
    assert sorted(listed) == ids  # arrangement check


# AC1: the number of trials and the radius the user chooses are the ones searched with.
async def test_chosen_number_of_trials_and_radius_are_searched_with(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(
        api_client,
        patients=[_chart()],
        trials=[_trial(HER2_BREAST, locations=[NEAR, FAR]), _trial(MIXED)],
    )
    page = await _open(workbench)

    await _search(page, max_trials=1, radius_miles=10)
    within_10 = str(_row(page, HER2_BREAST)[SITES_COLUMN])
    counts = _metrics(page)
    await _search(page, max_trials=1, radius_miles=50)
    within_50 = str(_row(page, HER2_BREAST)[SITES_COLUMN])

    assert (counts[EVALUATED], counts[NOT_EVALUATED]) == ("1", "1")
    assert NEAR_SITE in within_10 and FAR_SITE not in within_10
    assert NEAR_SITE in within_50 and FAR_SITE in within_50


# AC1: the number of trials starts at 10, allows 1 to 50, and the radius starts at the API's own
# default.
async def test_search_settings_start_at_the_contract_defaults(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    openapi = await _openapi(api_client)
    body = openapi["paths"][SEARCHES_URL]["post"]["requestBody"]["content"]["application/json"]
    api_radius = _resolve(openapi, body["schema"])["properties"]["radius_miles"]["default"]
    await _arrange(api_client, patients=[_chart()])

    page = await _open(workbench)

    max_trials = page.number_input(key="max_trials")
    assert max_trials.value == 10
    assert (max_trials.min, max_trials.max) == (1, 50)
    assert page.number_input(key="radius_miles").value == api_radius


# --- AC2 [Compliance]: searches are attributed to a fixed demo user ----------------------------


# AC2: the search and every evaluation it stores are audited under the demo user chosen.
async def test_search_is_audited_under_the_chosen_demo_user(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST)])

    page = await _open_and_search(workbench, actor_index=DEMO_USERS.index("Demo Physician"))

    assert not page.exception
    expected = {("demo-physician", "PHYSICIAN")}
    assert await _audit_actors(api_client, "PATIENT_SEARCH") == expected
    assert await _audit_actors(api_client, "MATCH_EVALUATED") == expected


# AC2: without a different choice, the search runs as the demo coordinator, selected first.
async def test_search_runs_as_the_demo_coordinator_by_default(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST)])

    await _open_and_search(workbench)

    expected = {("demo-coordinator", "COORDINATOR")}
    assert await _audit_actors(api_client, "PATIENT_SEARCH") == expected
    assert await _audit_actors(api_client, "MATCH_EVALUATED") == expected


# AC2: the identity is chosen from the fixed list, one is always chosen, and nothing on the page
# accepts typed text.
async def test_identity_comes_only_from_the_fixed_demo_user_list(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()])

    page = await _open(workbench)

    actor = page.selectbox(key="actor")
    assert actor.options == DEMO_USERS
    assert actor.index == 0
    assert not page.text_input and not page.text_area and not page.chat_input


# --- AC3 [Safety]: counts, and unevaluated trials never read as ineligible ---------------------


# AC3: the page shows how many trials passed the hard rules, were evaluated, were not yet
# evaluated, were ineligible and failed. With 4 of 5 trials passing and 3 asked for: one
# eligible, one ineligible, one failed, and the least relevant not yet evaluated.
async def test_page_shows_each_count_of_the_search(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(
        api_client,
        patients=[_chart()],
        trials=[_trial(nct) for nct in (HER2_BREAST, BREAST_A, BREAST_B, MIXED)]
        + [_trial(MALE_ONLY, sex="MALE")],
    )
    provider = _provider(
        {
            HER2_BREAST: _answer(ELIGIBLE_PAYLOAD),
            BREAST_A: _answer(INELIGIBLE_PAYLOAD),
            BREAST_B: REFUSED_BY_MODEL,
        },
        default=None,  # the least relevant trial must never reach the model
    )

    page = await _open_and_search(workbench, provider, max_trials=3)

    assert _metrics(page) == {
        PASSED: "4",
        EVALUATED: "2",
        NOT_EVALUATED: "1",
        INELIGIBLE: "1",
        FAILED: "1",
    }
    assert [row["NCT ID"] for row in _rows(page)] == [HER2_BREAST]


# AC3: when nothing is listed because the one evaluated trial was ineligible and the rest were
# not evaluated, the page says "not yet evaluated", never "ineligible" or "no match"; the word
# "ineligible" appears only in the ineligible count's label.
async def test_unevaluated_trials_never_read_as_ineligible_or_no_match(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST), _trial(MIXED)])
    provider = _provider({HER2_BREAST: _answer(INELIGIBLE_PAYLOAD)}, default=None)

    page = await _open_and_search(workbench, provider, max_trials=1)

    counts = _metrics(page)
    assert (counts[NOT_EVALUATED], counts[INELIGIBLE]) == ("1", "1")
    assert [label for label in counts if "ineligible" in label.lower()] == [INELIGIBLE]
    text = _page_text(page, metric_labels=False).lower()
    assert "ineligible" not in text
    assert "no match" not in text
    assert MIXED not in _page_text(page)  # an unevaluated trial is counted, not described


# --- AC4 [Safety]: the API's order, no re-sorting, no confidence -------------------------------


# AC4: results appear in the order the search returned them. The ELIGIBLE trial is the less
# relevant, has the higher NCT ID and the lower confidence, so any re-sort would move it.
async def test_results_keep_the_order_the_search_returned(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST), _trial(MIXED)])
    provider = _provider(
        {
            HER2_BREAST: _answer(MISSING_LVEF_PAYLOAD | {"model_reported_confidence": 0.97}),
            MIXED: _answer(ELIGIBLE_PAYLOAD | {"model_reported_confidence": 0.61}),
        }
    )

    page = await _open_and_search(workbench, provider, max_trials=2)
    async with api_client(provider) as api:  # the same search again: it reuses both results
        response = await api.post(
            SEARCHES_URL, json={"patient_id": PATIENT_ID, "max_trials": 2}, headers=EVALUATOR
        )

    assert response.status_code == 200, response.text
    api_order = [result["nct_id"] for result in response.json()["results"]]
    assert api_order == [MIXED, HER2_BREAST]  # arrangement check: verdict first
    assert [row["NCT ID"] for row in _rows(page)] == api_order


# AC4: the results are a static table (a Streamlit dataframe can be re-sorted by clicking a
# column header) and the page has no other control that could re-order them.
async def test_results_cannot_be_re_sorted(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST), _trial(MIXED)])

    page = await _open_and_search(workbench, max_trials=2)

    assert len(page.table) == 1
    assert not page.dataframe
    assert {box.key for box in page.selectbox} == {"actor", "patient"}
    assert not page.radio and not page.multiselect


# AC4: the model's self-reported confidence is never shown, in words or as a value.
async def test_model_confidence_is_never_shown(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST)])
    provider = _provider(default=ELIGIBLE_PAYLOAD | {"model_reported_confidence": 0.83})

    page = await _open_and_search(workbench, provider)

    text = _page_text(page)
    assert _rows(page)  # arrangement check: a result is shown
    assert "confidence" not in text.lower()
    assert "0.83" not in text and "83%" not in text and "83 %" not in text


# --- AC5 [Safety]: review status ---------------------------------------------------------------


# AC5: a result no clinician has reviewed reads as pending clinician review, and nothing is
# presented as approved.
async def test_unreviewed_results_read_as_pending_clinician_review(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST), _trial(MIXED)])

    page = await _open_and_search(workbench, max_trials=2)

    assert [row["Review status"] for row in _rows(page)] == [PENDING, PENDING]
    text = _page_text(page)
    assert ACCEPTED not in text
    assert "approved" not in text.lower()


# AC5: a result a physician accepted reads "Accepted by clinician", one rejected reads "Rejected
# by clinician", and an unreviewed one stays pending, side by side.
async def test_reviewed_results_show_the_clinicians_decision(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(
        api_client,
        patients=[_chart()],
        trials=[_trial(HER2_BREAST), _trial(BREAST_A), _trial(MIXED)],
    )
    provider = _provider()
    async with api_client(provider) as api:
        for nct_id, decision in ((HER2_BREAST, "ACCEPTED"), (BREAST_A, "REJECTED")):
            evaluated = await api.post(
                EVALUATE_URL, json={"patient_id": PATIENT_ID, "nct_id": nct_id}, headers=EVALUATOR
            )
            assert evaluated.status_code == 200, evaluated.text
            match = evaluated.json()
            reviewed = await api.post(
                f"{MATCHES_URL}/{match['id']}/reviews",
                json={
                    "decision": decision,
                    "evaluated_at": match["evaluated_at"],
                    "reason": "Chart and protocol checked against the cited clauses.",
                },
                headers=PHYSICIAN,
            )
            assert reviewed.status_code in (200, 201), reviewed.text

    page = await _open_and_search(workbench, provider, max_trials=3)

    assert _row(page, HER2_BREAST)["Review status"] == ACCEPTED
    assert _row(page, BREAST_A)["Review status"] == REJECTED
    assert _row(page, MIXED)["Review status"] == PENDING


# --- AC6 [Safety]: distances and unknown locations ---------------------------------------------


# AC6: distances are labelled straight-line miles, and a site whose distance is unknown is shown
# and flagged "distance unknown".
async def test_site_distances_are_straight_line_and_unknown_ones_are_flagged(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(
        api_client,
        patients=[_chart()],
        trials=[_trial(HER2_BREAST, locations=[NEAR]), _trial(MIXED, locations=[UNPLACED])],
    )

    page = await _open_and_search(workbench, max_trials=2)

    assert SITES_COLUMN in _tables(page)[0].value.columns
    measured = str(_row(page, HER2_BREAST)[SITES_COLUMN])
    assert NEAR_SITE in measured and "distance unknown" not in measured
    assert "distance unknown" in str(_row(page, MIXED)[SITES_COLUMN])


# AC6: a patient with no recorded location still gets every result, and the page says the
# patient's location is unknown.
async def test_patient_without_a_location_gets_every_result_and_a_warning(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    unlocated = _chart(
        UNLOCATED_PATIENT_ID, city=None, state=None, zip_code=None, latitude=None, longitude=None
    )
    await _arrange(
        api_client,
        patients=[unlocated],
        trials=[_trial(HER2_BREAST, locations=[NEAR]), _trial(MIXED, locations=[NEAR])],
    )

    page = await _open_and_search(workbench, patient_id=UNLOCATED_PATIENT_ID, max_trials=2)

    assert any(LOCATION_UNKNOWN in str(warning.value) for warning in page.warning)
    assert [row["NCT ID"] for row in _rows(page)] == [HER2_BREAST, MIXED]


# AC6: a patient whose location is known gets no such warning.
async def test_patient_with_a_location_gets_no_location_warning(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST, locations=[NEAR])])

    page = await _open_and_search(workbench)

    assert _rows(page)  # arrangement check
    assert LOCATION_UNKNOWN not in _page_text(page)


# --- AC7: one failed trial ---------------------------------------------------------------------


# AC7: a trial whose evaluation fails is shown as failed, and the other results are still shown.
async def test_failed_trial_is_marked_and_the_others_are_still_shown(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST), _trial(MIXED)])
    provider = _provider({HER2_BREAST: REFUSED_BY_MODEL})

    page = await _open_and_search(workbench, provider, max_trials=2)

    assert not page.exception
    assert [row["NCT ID"] for row in _rows(page)] == [MIXED]
    assert any(HER2_BREAST in text and "evaluation failed" in text for text in _messages(page))
    assert _metrics(page)[FAILED] == "1"


# --- AC8: refused, failed or unreachable -------------------------------------------------------


# AC8: when the service fails, the page shows the ProblemDetails title and detail with the
# request ID, and never the raw response body or a stack trace.
async def test_failed_search_shows_a_plain_message_with_the_request_id(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST)])
    async with api_client(_failing_service()) as api:
        problem = await api.post(SEARCHES_URL, json={"patient_id": PATIENT_ID}, headers=EVALUATOR)
    assert problem.status_code == 500, problem.text  # arrangement check: the search fails
    body = problem.json()

    page = await _open_and_search(workbench, _failing_service())

    assert not page.exception
    errors = [str(error.value) for error in page.error]
    assert any(
        body["title"] in error and body["detail"] in error and re.search(r"Request ID: \S+", error)
        for error in errors
    ), errors
    text = _page_text(page)
    for raw in ("Traceback", "RuntimeError", "synthetic provider wiring failure", '"status"'):
        assert raw not in text
    assert "{" not in "\n".join(errors)


# AC8: when the API cannot be reached, the page says so plainly, without a stack trace.
async def test_unreachable_api_shows_a_plain_message(monkeypatch: pytest.MonkeyPatch) -> None:
    page = await _open_unreachable(monkeypatch)

    assert not page.exception
    assert any(UNREACHABLE in str(error.value) for error in page.error)
    text = _page_text(page)
    assert "Traceback" not in text and "ConnectError" not in text


# --- AC10 [Privacy]: no patient location on screen ---------------------------------------------


# AC10: neither the picker nor the results show the patient's zip code or coordinates.
async def test_page_never_shows_the_patient_location(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST, locations=[NEAR])])

    page = await _open(workbench)
    before = _page_text(page)
    await _search(page)
    after = _page_text(page)

    assert _rows(page)  # arrangement check
    for value in PATIENT_LOCATION_VALUES:
        assert value not in before and value not in after


# --- AC12: the notice on every page ------------------------------------------------------------


# AC12: the notice is on the page before and after a search.
async def test_notice_is_shown_before_and_after_a_search(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST)])

    page = await _open(workbench)
    before = _page_text(page)
    await _search(page)

    assert NOTICE in before
    assert NOTICE in _page_text(page)


# AC12: the notice stays on the page when the search fails, when the API cannot be reached and
# when the registry is empty.
async def test_notice_is_shown_on_error_and_empty_pages(
    api_client: ApiClientFactory, workbench: Workbench, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = await _open(workbench)
    await _arrange(api_client, patients=[_chart()], trials=[_trial(HER2_BREAST)])
    failed = await _open_and_search(workbench, _failing_service())
    unreachable = await _open_unreachable(monkeypatch)

    assert EMPTY_REGISTRY in _page_text(empty)  # arrangement checks
    assert failed.error and unreachable.error
    for page in (empty, failed, unreachable):
        assert NOTICE in _page_text(page)


# --- AC13: empty registry ----------------------------------------------------------------------


# AC13: with no patients, the page says so and offers no search.
async def test_empty_registry_says_so_and_offers_no_search(
    api_client: ApiClientFactory, workbench: Workbench
) -> None:
    page = await _open(workbench)

    assert not page.exception
    assert EMPTY_REGISTRY in _page_text(page)
    assert page.button(key="search").disabled
    assert await _audit_actors(api_client, "PATIENT_SEARCH") == set()
