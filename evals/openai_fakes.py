"""Offline OpenAI fakes: a real `AsyncOpenAI` whose HTTP layer is a scripted `MockTransport`.

Faking at the transport (not mocking the SDK) means the real `chat.completions.parse()` path,
real SDK exception types, and the `TrialClinicalAssessment` guardrail all run under test.
`max_retries=0` keeps failures instant: the SDK's own backoff is never exercised here.
"""

import asyncio
import inspect
import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import httpx
from openai import AsyncOpenAI

from app.clients import EmbeddingClient, LLMClinicalReasoner
from app.clients.redacting_openai_client import RedactingOpenAIClient
from app.core.dependencies import _get_openai_client
from app.core.embeddings import CRITERIA_EMBEDDING_DIMENSIONS
from evals.ctgov_fakes import ScriptedTransport, Step

TEST_OPENAI_BASE_URL = "https://openai.test/v1"
TEST_MODEL = "gpt-test-model"


def chat_completion_response(
    content: dict[str, Any] | str | None,
    *,
    refusal: str | None = None,
    finish_reason: str = "stop",
) -> httpx.Response:
    """A `/chat/completions` 200 reply; dict content is JSON-encoded as the model would emit it.

    An assessment scripted by clause *status* (the readable outcome a test wants) is first turned
    into the model's wire format, a `patient_meets_condition` answer per clause; content already
    in wire format (`clause_findings`) is sent as is.
    """
    if isinstance(content, dict) and "clause_evaluations" in content:
        content = model_reply(content)
    text = json.dumps(content) if isinstance(content, dict) else content
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 0,
            "model": TEST_MODEL,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish_reason,
                    "message": {"role": "assistant", "content": text, "refusal": refusal},
                }
            ],
        },
    )


# The answer that yields a scripted status for a clause of a given type. Deliberately the only
# copy of this reverse table: the forward rule is tested on hand-written replies, never via this.
_ANSWER_FOR = {
    ("INCLUSION", "SATISFIED"): "YES",
    ("INCLUSION", "VIOLATED"): "NO",
    ("EXCLUSION", "SATISFIED"): "NO",
    ("EXCLUSION", "VIOLATED"): "YES",
}


def model_reply(assessment: dict[str, Any]) -> dict[str, Any]:
    """A status-scripted assessment as the model now returns it (`ClinicalAssessmentResponse`)."""
    findings = []
    for clause in assessment["clause_evaluations"]:
        finding = {k: v for k, v in clause.items() if k != "status"}
        status = str(clause["status"])
        finding["patient_meets_condition"] = _ANSWER_FOR.get(
            (str(clause["clause_type"]), status), "UNKNOWN"
        )
        findings.append(finding)
    reply = {k: v for k, v in assessment.items() if k != "clause_evaluations"}
    return reply | {"clause_findings": findings}


def openai_error_response(status_code: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={"error": {"message": message, "type": "test_error", "code": code, "param": None}},
    )


class KeyedChatTransport:
    """Answers each `/chat/completions` request by a key found in its body, so concurrent calls
    (cohort screening, US-3.3; patient search, US-3.4) get deterministic answers whatever order
    they arrive in. Subclasses name the key.

    Records the keys asked about, and the most requests ever in flight at once: each request
    yields to the event loop a few times before answering, so overlapping calls really overlap.
    """

    _KEY: re.Pattern[str]

    def __init__(
        self,
        responses: Mapping[str, httpx.Response] | None = None,
        default: dict[str, Any] | None = None,
    ) -> None:
        self._responses = dict(responses or {})
        self._default = default
        self.keys: list[str] = []
        self.request_bodies: list[str] = []
        self._in_flight = 0
        self.peak_in_flight = 0

    async def handler(self, request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        match = self._KEY.search(body)
        if match is None:
            raise AssertionError(f"chat request has no {self._KEY.pattern}")
        key = match.group(1)
        self.keys.append(key)
        self.request_bodies.append(body)
        self._in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self._in_flight)
        try:
            for _ in range(5):
                await asyncio.sleep(0)  # yield only: lets other calls start, waits for no time
        finally:
            self._in_flight -= 1
        if key in self._responses:
            return self._responses[key]
        if self._default is None:
            raise AssertionError(f"unexpected chat request for {key}")
        return chat_completion_response(self._default)

    def as_mock(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


class PatientKeyedChatTransport(KeyedChatTransport):
    """Keyed by the synthetic patient a request is about (one trial, many patients)."""

    _KEY = re.compile(r'\\?"patient_id\\?":\s*\\?"(SYNTH-PT-[\w-]+)')

    @property
    def patient_ids(self) -> list[str]:
        return self.keys


class TrialKeyedChatTransport(KeyedChatTransport):
    """Keyed by the trial a request is about (one patient, many trials)."""

    _KEY = re.compile(r'\\?"nct_id\\?":\s*\\?"(NCT\d{8})')

    @property
    def nct_ids(self) -> list[str]:
        return self.keys


def fake_reasoner(transport: ScriptedTransport | KeyedChatTransport) -> LLMClinicalReasoner:
    client = AsyncOpenAI(
        api_key="test-key",
        base_url=TEST_OPENAI_BASE_URL,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=transport.as_mock()),
    )
    return LLMClinicalReasoner(RedactingOpenAIClient(client), model=TEST_MODEL)


# --- Synthetic structured-output payloads (what the model returns) ----------------------------

LVEF_CRITERION = "LVEF >= 50% by echocardiogram or MUGA"
LVEF_FLAG = "LVEF / Echocardiogram"
HER2_EVIDENCE = "biomarkers: HER2 POSITIVE (IHC 3)"


def clause_payload(
    status: str,
    clause_type: str = "INCLUSION",
    criterion_id: str | None = "I1",
    **fields: Any,
) -> dict[str, Any]:
    return {
        "criterion_id": criterion_id,
        "clause_type": str(clause_type),
        "criterion_text": "HER2-positive breast cancer",
        "status": str(status),
        "patient_evidence": HER2_EVIDENCE,
    } | fields


def assessment_payload(
    overall_status: str,
    clauses: list[dict[str, Any]],
    missing_information_flags: list[str] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    return {
        "overall_status": str(overall_status),
        "model_reported_confidence": 0.9,
        "summary_rationale": "Synthetic rationale.",
        "clause_evaluations": clauses,
        "missing_information_flags": missing_information_flags or [],
    } | fields


# Both payloads answer every item of evals.helpers.SYNTHETIC_CRITERIA once split:
# I1 HER2-positive, I2 ECOG 0-1, I3 LVEF >= 50%, E1 active CNS metastases.
ECOG_CLAUSE = clause_payload(
    "SATISFIED",
    criterion_id="I2",
    criterion_text="ECOG 0-1",
    patient_evidence="ecog_performance_status: 1",
)
CNS_CLAUSE = clause_payload(
    "SATISFIED",
    "EXCLUSION",
    criterion_id="E1",
    criterion_text="Active CNS metastases",
    patient_evidence="imaging: brain MRI without metastases",
)
ELIGIBLE_PAYLOAD = assessment_payload(
    "ELIGIBLE",
    [
        clause_payload("SATISFIED"),
        ECOG_CLAUSE,
        clause_payload(
            "SATISFIED",
            criterion_id="I3",
            criterion_text=LVEF_CRITERION,
            patient_evidence="imaging: LVEF 62% on echocardiogram",
        ),
        CNS_CLAUSE,
    ],
)
# The model over-claims ELIGIBLE despite an unknown LVEF; the guardrail must cap it.
MISSING_LVEF_PAYLOAD = assessment_payload(
    "ELIGIBLE",
    [
        clause_payload("SATISFIED"),
        ECOG_CLAUSE,
        clause_payload(
            "UNKNOWN_NEEDS_LABS",
            criterion_id="I3",
            criterion_text=LVEF_CRITERION,
            patient_evidence="Not documented in chart",
        ),
        CNS_CLAUSE,
    ],
    [LVEF_FLAG],
)


# --- Embeddings (US-3.1) ----------------------------------------------------------------------

TEST_EMBEDDING_MODEL = "embedding-test-model"
# Each keyword owns one axis, so texts sharing more keywords are nearer (cosine distance).
# (Avoid lab names: "egfr" would also match the eGFR kidney lab on most charts.)
EMBEDDING_KEYWORDS = ("breast", "her2", "lung", "nsclc", "prostate", "colorectal", "leukemia")


def keyword_vector(text: str) -> list[float]:
    """A deterministic stand-in for a real embedding: one axis per keyword found in `text`.

    The last axis is always set, so no vector is all zeros (cosine distance is undefined there).
    """
    lowered = text.lower()
    vector = [0.0] * CRITERIA_EMBEDDING_DIMENSIONS
    for axis, keyword in enumerate(EMBEDDING_KEYWORDS):
        if keyword in lowered:
            vector[axis] = 1.0
    vector[-1] = 0.1
    return vector


def embedding_response(vectors: Sequence[Sequence[float]]) -> httpx.Response:
    """An `/embeddings` 200 reply, one item per vector in order."""
    return httpx.Response(
        200,
        json={
            "object": "list",
            "model": TEST_EMBEDDING_MODEL,
            "data": [
                {"object": "embedding", "index": index, "embedding": list(vector)}
                for index, vector in enumerate(vectors)
            ],
            "usage": {"prompt_tokens": 0, "total_tokens": 0},
        },
    )


class EmbeddingTransport:
    """Answers every `/embeddings` request with `vector_for(text)` per input, unless a scripted
    failure is queued first. Records every request and the texts it carried."""

    def __init__(
        self, vector_for: Callable[[str], list[float]] = keyword_vector, *failures: Step
    ) -> None:
        self._vector_for = vector_for
        self._failures = list(failures)
        self.requests: list[httpx.Request] = []

    @property
    def inputs(self) -> list[list[str]]:
        return [json.loads(request.content)["input"] for request in self.requests]

    def fail_next(self, *failures: Step) -> None:
        self._failures.extend(failures)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self._failures:
            failure = self._failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return failure
        texts = json.loads(request.content)["input"]
        return embedding_response([self._vector_for(text) for text in texts])

    def as_mock(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def fake_embedding_client(
    transport: EmbeddingTransport | ScriptedTransport | httpx.MockTransport,
    *,
    batch_size: int = 16,
    max_concurrent_batches: int = 5,
) -> EmbeddingClient:
    mock = transport if isinstance(transport, httpx.MockTransport) else transport.as_mock()
    client = AsyncOpenAI(
        api_key="test-key",
        base_url=TEST_OPENAI_BASE_URL,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=mock),
    )
    return EmbeddingClient(
        RedactingOpenAIClient(client),
        model=TEST_EMBEDDING_MODEL,
        batch_size=batch_size,
        max_concurrent_batches=max_concurrent_batches,
    )


def fake_openai_provider(
    *,
    chat: ScriptedTransport | KeyedChatTransport | None = None,
    embeddings: EmbeddingTransport | ScriptedTransport | None = None,
) -> dict[Callable[..., Any], Callable[[], Any]]:
    """Dependency overrides that put a fake AI provider behind the app, for black-box tests.

    Only the raw SDK client is replaced, so the app's own factories and any wrapper they apply
    (such as PII scrubbing) still run, and the transports record exactly what left the app.
    Pass the result to `api_client(...)`; acceptance tests then never name an `app/` symbol.
    """
    routes = {"/embeddings": embeddings, "/chat/completions": chat}

    async def route(request: httpx.Request) -> httpx.Response:
        for suffix, transport in routes.items():
            if request.url.path.endswith(suffix):
                if transport is None:
                    raise AssertionError(f"no fake {suffix.strip('/').split('/')[0]} transport")
                response = transport.handler(request)
                return await response if inspect.isawaitable(response) else response
        raise AssertionError(f"unexpected AI provider request: {request.url.path}")

    client = AsyncOpenAI(
        api_key="test-key",
        base_url=TEST_OPENAI_BASE_URL,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(route)),
    )
    return {_get_openai_client: lambda: client}
