"""Offline OpenAI fakes: a real `AsyncOpenAI` whose HTTP layer is a scripted `MockTransport`.

Faking at the transport (not mocking the SDK) means the real `chat.completions.parse()` path,
real SDK exception types, and the `TrialClinicalAssessment` guardrail all run under test.
`max_retries=0` keeps failures instant: the SDK's own backoff is never exercised here.
"""

import json
from collections.abc import Callable, Sequence
from typing import Any

import httpx
from openai import AsyncOpenAI

from app.clients import EmbeddingClient, LLMClinicalReasoner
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
    """A `/chat/completions` 200 reply; dict content is JSON-encoded as the model would emit it."""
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


def openai_error_response(status_code: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={"error": {"message": message, "type": "test_error", "code": code, "param": None}},
    )


def fake_reasoner(transport: ScriptedTransport) -> LLMClinicalReasoner:
    client = AsyncOpenAI(
        api_key="test-key",
        base_url=TEST_OPENAI_BASE_URL,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=transport.as_mock()),
    )
    return LLMClinicalReasoner(client, model=TEST_MODEL)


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
    transport: EmbeddingTransport | ScriptedTransport, *, batch_size: int = 16
) -> EmbeddingClient:
    client = AsyncOpenAI(
        api_key="test-key",
        base_url=TEST_OPENAI_BASE_URL,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=transport.as_mock()),
    )
    return EmbeddingClient(client, model=TEST_EMBEDDING_MODEL, batch_size=batch_size)
