"""US-5.1 Automated PII Redaction Guardrail: acceptance tests (black-box, HTTP only).

Every test names the acceptance criterion it traces to. Redaction is observed at the AI provider:
the fake provider records the text of every chat and embedding request that left the app. The
criteria, the contract and the tester's readings are in docs/user-stories.md, US-5.1: see its
Acceptance tests block.
"""

import copy
import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from evals.ctgov_fakes import ScriptedTransport, ctgov_page, ctgov_study
from evals.helpers import (
    FEMALE_STUDY_NCT_ID,
    ApiClientFactory,
    core_patient,
    seed_eligibility_fixtures,
)
from evals.openai_fakes import (
    CNS_CLAUSE,
    ECOG_CLAUSE,
    ELIGIBLE_PAYLOAD,
    LVEF_CRITERION,
    EmbeddingTransport,
    PatientKeyedChatTransport,
    assessment_payload,
    chat_completion_response,
    clause_payload,
    fake_openai_provider,
    openai_error_response,
)

ELIGIBILITY_URL = "/api/v1/eligibility"
EVALUATE_URL = f"{ELIGIBILITY_URL}/evaluate"
MATCHES_URL = f"{ELIGIBILITY_URL}/matches"
SCREENINGS_URL = f"{ELIGIBILITY_URL}/cohort-screenings"
SEARCHES_URL = f"{ELIGIBILITY_URL}/patient-searches"
PATIENTS_URL = "/api/v1/patients"
SEED_URL = f"{PATIENTS_URL}/seed"
INGEST_URL = "/api/v1/studies/ingest"
REFRESH_URL = "/api/v1/studies/embeddings/refresh"
AUDIT_LOGS_URL = "/api/v1/audit-logs"

PATIENT_ID = "SYNTH-PT-001"  # 54, female, HER2+: passes the female-only study's hard rules
EVALUATOR = {"X-Actor-ID": "coordinator-7"}
RECRUITER = {"X-Actor-ID": "recruiter-3", "X-Actor-Role": "RECRUITER"}

PLACEHOLDERS = {
    "SSN": "[REDACTED_SSN]",
    "PHONE": "[REDACTED_PHONE]",
    "EMAIL": "[REDACTED_EMAIL]",
    "MRN": "[REDACTED_MRN]",
}

# Every recognised form in the contract: (kind, text written in the chart, fragments of the
# identifier that must not reach the provider). For an MRN only the number or code is the
# identifier; the label may stay.
IDENTIFIER_FORMS = [
    ("SSN", "123-45-6789", ("123-45-6789", "45-6789")),
    ("SSN", "123 45 6789", ("123 45 6789", "45 6789")),
    ("PHONE", "(555) 123-4567", ("(555) 123-4567", "123-4567")),
    ("PHONE", "555-123-4567", ("555-123-4567", "123-4567")),
    ("PHONE", "555.123.4567", ("555.123.4567", "123.4567")),
    ("PHONE", "+1 555 123 4567", ("555 123 4567", "123 4567")),
    ("EMAIL", "jane.doe@example.org", ("jane.doe@example.org", "jane.doe")),
    ("MRN", "MRN: 778899", ("778899",)),
    ("MRN", "mrn-00123", ("00123",)),
    ("MRN", "Medical record number # A55120", ("A55120",)),
]
FORM_IDS = [text for _, text, _ in IDENTIFIER_FORMS]

# One identifier of each kind, as they are written in the charts below.
SSN, PHONE, EMAIL, MRN = "123-45-6789", "(555) 123-4567", "jane.doe@example.org", "MRN: 778899"
SECRETS = ("123-45-6789", "45-6789", "123-4567", "jane.doe@example.org", "778899")
ALL_KINDS_TEXT = f"Breast cancer; SSN {SSN}; call {PHONE}; email {EMAIL}; {MRN}"
CHART_MARKER = "Breast cancer;"  # finds the requests that carry the text above

# Clinical values the contract says must pass through unchanged, interleaved with identifiers.
CLINICAL_VALUES = (
    "eGFR 68.5 mL/min",
    "ECOG 1",
    "ANC >= 1500/uL",
    "2026-01-15",
    "NCT09990001",
    "123456789",
    "5551234567",
)
MIXED_TEXT = (
    f"eGFR 68.5 mL/min ({MRN}); ECOG 1, SSN {SSN}; ANC >= 1500/uL on 2026-01-15; "
    f"prior NCT09990001; registry 123456789; lab ref 5551234567; call {PHONE}; {EMAIL}"
)
# What the evaluation request alone carries: the synthetic patient ID (the embedded query omits
# it, US-3.1) and what the female-only study sends of itself (evals.helpers.SYNTHETIC_CRITERIA).
REQUEST_VALUES = (
    "SYNTH-PT-001",
    "I1",
    "I2",
    "I3",
    "E1",
    "ECOG 0-1",
    "LVEF >= 50%",
    FEMALE_STUDY_NCT_ID,
)


# --- Arrangement ------------------------------------------------------------------------------


OpenApi = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


@pytest.fixture
async def open_api(db_session: AsyncSession, api_client: ApiClientFactory) -> OpenApi:
    """Seed the core patients and the two site-less studies; return a client factory.

    The app is built inside each test, so `capsys` (AC6) is already capturing its stdout.
    """
    await seed_eligibility_fixtures(db_session)

    def _open(
        *,
        chat: ScriptedTransport | PatientKeyedChatTransport | None = None,
        embeddings: EmbeddingTransport | None = None,
        ctgov: ScriptedTransport | None = None,
    ) -> AbstractAsyncContextManager[httpx.AsyncClient]:
        overrides = fake_openai_provider(chat=chat, embeddings=embeddings)
        if ctgov is not None:
            overrides |= _fake_ctgov(ctgov)
        return api_client(overrides)

    return _open


def _fake_ctgov(transport: ScriptedTransport) -> dict[Callable[..., Any], Callable[[], Any]]:
    """ClinicalTrials.gov overrides without naming an app symbol (see the story's Readings).

    `fake_ctgov_provider` does not exist yet: it is the ClinicalTrials.gov twin of
    `fake_openai_provider`, proposed to the developer.
    """
    from evals.ctgov_fakes import fake_ctgov_provider  # type: ignore[attr-defined]

    return fake_ctgov_provider(transport)


def _chart(
    *,
    condition: str | None = None,
    biomarker: str | None = None,
    lab: str | None = None,
    medication: str | None = None,
) -> dict[str, Any]:
    """SYNTH-PT-001's chart with free text added to the named fields."""
    chart = core_patient(PATIENT_ID).model_dump(mode="json")
    if condition is not None:
        chart["conditions"].append(chart["conditions"][0] | {"display": condition})
    if biomarker is not None:
        chart["biomarkers"].append(chart["biomarkers"][0] | {"name": biomarker})
    if lab is not None:
        chart["lab_results"].append(chart["lab_results"][0] | {"name": lab})
    if medication is not None:
        chart["medications"].append(medication)
    return chart


async def _seed(api: httpx.AsyncClient, chart: dict[str, Any]) -> None:
    """Seed through the API, so the chart version is in the audit ledger as in production."""
    response = await api.post(SEED_URL, json={"patients": [chart]})
    assert response.status_code == 200, response.text


async def _evaluate(api: httpx.AsyncClient) -> dict[str, Any]:
    response = await api.post(
        EVALUATE_URL,
        json={"patient_id": PATIENT_ID, "nct_id": FEMALE_STUDY_NCT_ID},
        headers=EVALUATOR,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _keyed_chat() -> PatientKeyedChatTransport:
    return PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)


def _chat_texts(transport: ScriptedTransport | PatientKeyedChatTransport) -> list[str]:
    if isinstance(transport, PatientKeyedChatTransport):
        return list(transport.request_bodies)
    return [request.content.decode() for request in transport.requests]


def _embedded_texts(transport: EmbeddingTransport) -> list[str]:
    return [text for texts in transport.inputs for text in texts]


def _mentioning(texts: list[str], marker: str) -> list[str]:
    found = [text for text in texts if marker in text]
    assert found, f"no request carried {marker!r}"
    return found


def _assert_scrubbed(texts: list[str]) -> None:
    """Every text carries a placeholder of each kind, and no identifier fragment."""
    assert texts, "nothing reached the AI provider"
    for text in texts:
        for secret in SECRETS:
            assert secret not in text
        for placeholder in PLACEHOLDERS.values():
            assert placeholder in text


def _assert_carry_no_identifier(texts: list[str]) -> None:
    assert texts, "nothing reached the AI provider"
    leaks = [secret for text in texts for secret in SECRETS if secret in text]
    assert leaks == []


def _pii_events(stdout: str) -> list[dict[str, Any]]:
    """The `pii.redacted` lines among the app's single-line JSON logs."""
    events = []
    for line in stdout.splitlines():
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get("message") == "pii.redacted":
            events.append(payload)
    return events


COUNT_KEYS = ("pii_redacted_ssn", "pii_redacted_phone", "pii_redacted_email", "pii_redacted_mrn")


def _counts(events: list[dict[str, Any]], request_kind: str) -> dict[str, int]:
    of_kind = [e for e in events if e["pii_request_kind"] == request_kind]
    return {key: sum(e[key] for e in of_kind) for key in COUNT_KEYS}


async def _screen(api: httpx.AsyncClient, *, max_candidates: int = 10) -> httpx.Response:
    return await api.post(
        SCREENINGS_URL,
        json={"nct_id": FEMALE_STUDY_NCT_ID, "max_candidates": max_candidates},
        headers=RECRUITER,
    )


async def _search(api: httpx.AsyncClient) -> httpx.Response:
    return await api.post(
        SEARCHES_URL, json={"patient_id": PATIENT_ID, "max_trials": 2}, headers=EVALUATOR
    )


async def _list_candidates(api: httpx.AsyncClient) -> httpx.Response:
    return await api.get(f"{PATIENTS_URL}/{PATIENT_ID}/candidate-trials")


# --- AC1: every request of an evaluation ------------------------------------------------------


# AC1 [Privacy]: each recognised form of each identifier, written in the chart, is replaced by its
# labelled placeholder in the request that evaluates the patient, and appears nowhere in it.
@pytest.mark.parametrize(("kind", "text", "fragments"), IDENTIFIER_FORMS, ids=FORM_IDS)
async def test_each_identifier_form_is_replaced_in_the_evaluation_request(
    open_api: OpenApi, kind: str, text: str, fragments: tuple[str, ...]
) -> None:
    chat = _keyed_chat()
    async with open_api(chat=chat) as api:
        await _seed(api, _chart(condition=f"Breast cancer, referral note {text}"))

        await _evaluate(api)

    requests = _chat_texts(chat)
    assert requests
    for request in requests:
        assert PLACEHOLDERS[kind] in request
        for fragment in fragments:
            assert fragment not in request


# AC1 [Privacy]: "in any field": identifiers in a condition, a biomarker, a lab and a medication
# are all replaced.
async def test_identifiers_in_any_chart_field_are_replaced(open_api: OpenApi) -> None:
    chat = _keyed_chat()
    chart = _chart(
        condition=f"Breast cancer, SSN {SSN}",
        biomarker=f"HER2 retest, {MRN}",
        lab=f"Hemoglobin, results to {EMAIL}",
        medication=f"trastuzumab, pharmacy {PHONE}",
    )
    async with open_api(chat=chat) as api:
        await _seed(api, chart)

        await _evaluate(api)

    _assert_scrubbed(_chat_texts(chat))


# AC1 [Privacy]: the follow-up that asks again about skipped criteria is scrubbed too.
async def test_follow_up_for_skipped_criteria_is_scrubbed(open_api: OpenApi) -> None:
    lvef = clause_payload(
        "SATISFIED",
        criterion_id="I3",
        criterion_text=LVEF_CRITERION,
        patient_evidence="imaging: LVEF 62% on echocardiogram",
    )
    chat = ScriptedTransport(
        # The first pass answers I1 and I2 only, so I3 and E1 are asked again.
        chat_completion_response(
            assessment_payload("ELIGIBLE", [clause_payload("SATISFIED"), ECOG_CLAUSE])
        ),
        chat_completion_response(assessment_payload("ELIGIBLE", [lvef, CNS_CLAUSE])),
    )
    async with open_api(chat=chat) as api:
        await _seed(api, _chart(condition=ALL_KINDS_TEXT))

        await _evaluate(api)

    requests = _chat_texts(chat)
    assert len(requests) == 2  # arrangement check: the follow-up was sent
    _assert_scrubbed(requests)


# AC1 [Privacy]: a patient evaluated by a cohort screening is evaluated over scrubbed text, and
# no request of the screening carries an identifier.
async def test_cohort_screening_evaluates_only_scrubbed_text(open_api: OpenApi) -> None:
    chat = _keyed_chat()
    async with open_api(chat=chat) as api:
        await _seed(api, _chart(condition=ALL_KINDS_TEXT))

        response = await _screen(api)

    assert response.status_code == 200, response.text
    chats = _chat_texts(chat)
    _assert_carry_no_identifier(chats)
    _assert_scrubbed(_mentioning(chats, CHART_MARKER))


# --- AC2: every embedding request -------------------------------------------------------------


# AC2 [Privacy]: the patient text embedded for a candidate-trial listing is scrubbed.
async def test_patient_text_embedded_for_candidate_listing_is_scrubbed(open_api: OpenApi) -> None:
    embeddings = EmbeddingTransport()
    async with open_api(embeddings=embeddings) as api:
        await _seed(api, _chart(condition=ALL_KINDS_TEXT))

        response = await _list_candidates(api)

    assert response.status_code == 200, response.text
    texts = _embedded_texts(embeddings)
    _assert_carry_no_identifier(texts)
    _assert_scrubbed(_mentioning(texts, CHART_MARKER))


# AC2 [Privacy]: the patient text embedded for a trial search is scrubbed, and so is every
# evaluation request the search sends.
async def test_patient_search_embeds_and_evaluates_only_scrubbed_text(open_api: OpenApi) -> None:
    chat, embeddings = _keyed_chat(), EmbeddingTransport()
    async with open_api(chat=chat, embeddings=embeddings) as api:
        await _seed(api, _chart(condition=ALL_KINDS_TEXT))

        response = await _search(api)

    assert response.status_code == 200, response.text
    texts = _embedded_texts(embeddings)
    _assert_carry_no_identifier(texts)
    _assert_scrubbed(_mentioning(texts, CHART_MARKER))
    _assert_scrubbed(_chat_texts(chat))


# AC2 [Privacy]: the patient text embedded to order a cohort screening is scrubbed. Patients are
# ordered by chart similarity only when more are pending than the cap (US-3.3) and the trial has
# a vector: six of the core patients pass the female-only study, so a cap of 2 forces ordering,
# and the refresh gives the trial its vector first.
async def test_patient_text_embedded_for_cohort_screening_is_scrubbed(
    open_api: OpenApi,
) -> None:
    embeddings = EmbeddingTransport()
    async with open_api(chat=_keyed_chat(), embeddings=embeddings) as api:
        await _seed(api, _chart(condition=ALL_KINDS_TEXT))
        refreshed = await api.post(REFRESH_URL, json={"limit": 5})
        assert refreshed.status_code == 200, refreshed.text  # arrangement check

        response = await _screen(api, max_candidates=2)

    assert response.status_code == 200, response.text
    assert response.json()["ranking_applied"] is True  # arrangement check: charts were embedded
    texts = _embedded_texts(embeddings)
    _assert_carry_no_identifier(texts)
    _assert_scrubbed(_mentioning(texts, CHART_MARKER))


# A trial whose registry text carries contact details, as real eligibility sections do.
TRIAL_WITH_CONTACTS = ctgov_study(
    "NCT09990301",
    eligibilityCriteria=(
        "Inclusion Criteria:\n* ECOG 0-1\n"
        f"* Referral: call {PHONE} or email {EMAIL}\n"
        f"* Bring the consent form (SSN {SSN} not required) and {MRN}"
    ),
)


# AC2 [Privacy]: the trial text embedded at ingestion is scrubbed.
async def test_trial_text_embedded_at_ingestion_is_scrubbed(open_api: OpenApi) -> None:
    embeddings = EmbeddingTransport()
    ctgov = ScriptedTransport(ctgov_page(TRIAL_WITH_CONTACTS))
    async with open_api(embeddings=embeddings, ctgov=ctgov) as api:
        response = await api.post(INGEST_URL, json={})

    assert response.status_code == 200, response.text
    assert response.json()["embedded"] == 1
    _assert_scrubbed(_embedded_texts(embeddings))


# AC2 [Privacy]: the trial text embedded by the embedding refresh is scrubbed.
async def test_trial_text_embedded_by_the_refresh_is_scrubbed(open_api: OpenApi) -> None:
    # Ingestion's own embedding is refused, so the trial waits for the refresh.
    at_ingestion = EmbeddingTransport()
    at_ingestion.fail_next(openai_error_response(400, "invalid_request_error", "Refused."))
    by_refresh = EmbeddingTransport()
    ctgov = ScriptedTransport(ctgov_page(TRIAL_WITH_CONTACTS))
    async with open_api(embeddings=at_ingestion, ctgov=ctgov) as api:
        ingested = await api.post(INGEST_URL, json={})
    async with open_api(embeddings=by_refresh) as api:
        refreshed = await api.post(REFRESH_URL, json={"limit": 5})

    assert ingested.status_code == 200, ingested.text
    assert ingested.json()["embedding_pending"] == 1  # arrangement check
    assert refreshed.status_code == 200, refreshed.text
    texts = _embedded_texts(by_refresh)
    _assert_carry_no_identifier(texts)
    _assert_scrubbed(_mentioning(texts, "Referral"))


# --- AC3: clinical values pass through --------------------------------------------------------


# AC3 [Safety]: lab values and units, scores, dates, trial and criterion IDs and bare digit runs
# reach the provider unchanged, while the identifiers written beside them are redacted.
async def test_clinical_values_reach_the_provider_unchanged(open_api: OpenApi) -> None:
    chat, embeddings = _keyed_chat(), EmbeddingTransport()
    async with open_api(chat=chat, embeddings=embeddings) as api:
        await _seed(api, _chart(condition=MIXED_TEXT))

        await _evaluate(api)
        listed = await _list_candidates(api)

    assert listed.status_code == 200, listed.text
    (request,) = _chat_texts(chat)
    query = _mentioning(_embedded_texts(embeddings), "eGFR 68.5 mL/min")
    for text in [request, *query]:
        for value in CLINICAL_VALUES:
            assert value in text
    for value in REQUEST_VALUES:
        assert value in request
    _assert_scrubbed([request, *query])


# --- AC4: redaction never blocks --------------------------------------------------------------


# AC4: given a chart with identifiers, the evaluation completes and is stored as usual.
# Regression guard: green before US-5.1, since nothing refused such a chart.
async def test_evaluation_with_identifiers_completes_and_is_stored(open_api: OpenApi) -> None:
    async with open_api(chat=_keyed_chat()) as api:
        await _seed(api, _chart(condition=ALL_KINDS_TEXT))

        match = await _evaluate(api)
        detail = await api.get(f"{MATCHES_URL}/{match['id']}")
        audited = await api.get(AUDIT_LOGS_URL, params={"action": "MATCH_EVALUATED"})

    assert match["overall_status"] == "ELIGIBLE"
    assert detail.status_code == 200, detail.text
    assert detail.json()["overall_status"] == "ELIGIBLE"
    assert audited.json()["total"] == 1


# AC4: one patient's identifiers never fail a cohort screening: they are shortlisted as usual.
# Regression guard: green before US-5.1.
async def test_cohort_screening_with_identifiers_completes(open_api: OpenApi) -> None:
    async with open_api(chat=_keyed_chat(), embeddings=EmbeddingTransport()) as api:
        await _seed(api, _chart(condition=ALL_KINDS_TEXT))

        response = await _screen(api)

    assert response.status_code == 200, response.text
    (entry,) = [e for e in response.json()["shortlist"] if e["patient_id"] == PATIENT_ID]
    assert entry["overall_status"] == "ELIGIBLE"


# --- AC5: what is stored is not redacted ------------------------------------------------------


# AC5 [Compliance]: the stored chart, the evaluated chart rebuilt from the audit ledger and its
# integrity check are unchanged; the AI's answer is stored as returned, placeholder included.
# Regression guard: green before US-5.1; it fails if redaction is applied to what is stored.
async def test_stored_chart_and_ai_answer_are_kept_as_written(open_api: OpenApi) -> None:
    quoted = f"conditions: Breast cancer; {PLACEHOLDERS['MRN']}"
    reply = copy.deepcopy(ELIGIBLE_PAYLOAD)
    reply["clause_evaluations"][0]["patient_evidence"] = quoted
    async with open_api(chat=PatientKeyedChatTransport(default=reply)) as api:
        await _seed(api, _chart(condition=ALL_KINDS_TEXT))

        match = await _evaluate(api)
        stored = (await api.get(f"{PATIENTS_URL}/{PATIENT_ID}")).json()
        detail = (await api.get(f"{MATCHES_URL}/{match['id']}")).json()
        audit = (await api.get(AUDIT_LOGS_URL, params={"limit": 100})).json()

    assert ALL_KINDS_TEXT in [c["display"] for c in stored["conditions"]]
    evaluated = detail["evaluated_patient_chart"]
    assert ALL_KINDS_TEXT in [c["display"] for c in evaluated["conditions"]]
    assert detail["evaluated_patient_chart_verified"] is True
    assert detail["patient_chart_changed_since_evaluation"] is False
    assert audit["items"] and all(e["integrity_verified"] for e in audit["items"])
    first = next(c for c in detail["clause_evaluations"] if c["criterion_id"] == "I1")
    assert first["patient_evidence"] == quoted


# --- AC6: redactions are logged as counts -----------------------------------------------------


# AC6 [Privacy]: each redaction is logged with a count per kind and the request kind, never the
# values themselves.
async def test_redactions_are_logged_as_counts_by_request_kind(
    open_api: OpenApi, capsys: pytest.CaptureFixture[str]
) -> None:
    text = f"Breast cancer; SSN {SSN} and 987-65-4321; call {PHONE}; {EMAIL}; {MRN}"
    async with open_api(chat=_keyed_chat(), embeddings=EmbeddingTransport()) as api:
        await _seed(api, _chart(condition=text))
        capsys.readouterr()  # only what the requests below log

        await _evaluate(api)
        listed = await _list_candidates(api)

    assert listed.status_code == 200, listed.text
    stdout = capsys.readouterr().out
    events = _pii_events(stdout)
    assert events
    for event in events:
        assert set(COUNT_KEYS) <= event.keys()
        assert event["pii_request_kind"] in {"clinical_reasoning", "embedding"}
    expected = dict(zip(COUNT_KEYS, (2, 1, 1, 1), strict=True))
    assert _counts(events, "clinical_reasoning") == expected
    assert _counts(events, "embedding") == expected
    for secret in (*SECRETS, "987-65-4321", "65-4321"):
        assert secret not in stdout


# AC6 [Privacy]: nothing is logged when nothing was found.
# Regression guard: green before US-5.1, since no such event existed.
async def test_nothing_is_logged_when_nothing_was_found(
    open_api: OpenApi, capsys: pytest.CaptureFixture[str]
) -> None:
    async with open_api(chat=_keyed_chat(), embeddings=EmbeddingTransport()) as api:
        await _evaluate(api)  # the pinned core chart carries no identifiers
        listed = await _list_candidates(api)

    assert listed.status_code == 200, listed.text
    assert _pii_events(capsys.readouterr().out) == []


# --- AC7: no path reaches the provider unscrubbed ---------------------------------------------


# AC7 [Security]: every endpoint that reaches the AI provider with patient text, driven over one
# chart that carries every kind of identifier, sends no identifier in any chat or embedding
# request. (Trial text, from ingestion and the refresh, is driven by the AC2 tests.)
async def test_no_request_from_any_endpoint_carries_an_identifier(open_api: OpenApi) -> None:
    chat, embeddings = _keyed_chat(), EmbeddingTransport()
    async with open_api(chat=chat, embeddings=embeddings) as api:
        await _seed(api, _chart(condition=ALL_KINDS_TEXT, medication=f"tamoxifen, {PHONE}"))

        responses = [
            await _list_candidates(api),
            await api.post(
                EVALUATE_URL,
                json={"patient_id": PATIENT_ID, "nct_id": FEMALE_STUDY_NCT_ID},
                headers=EVALUATOR,
            ),
            await _search(api),
            await _screen(api),
        ]

    assert [r.status_code for r in responses] == [200] * len(responses)
    _assert_carry_no_identifier(_chat_texts(chat))
    _assert_carry_no_identifier(_embedded_texts(embeddings))
