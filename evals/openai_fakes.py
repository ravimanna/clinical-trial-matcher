"""Offline OpenAI fakes: a real `AsyncOpenAI` whose HTTP layer is a scripted `MockTransport`.

Faking at the transport (not mocking the SDK) means the real `chat.completions.parse()` path,
real SDK exception types, and the `TrialClinicalAssessment` guardrail all run under test.
`max_retries=0` keeps failures instant: the SDK's own backoff is never exercised here.
"""

import json
from typing import Any

import httpx
from openai import AsyncOpenAI

from app.clients import LLMClinicalReasoner
from evals.ctgov_fakes import ScriptedTransport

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


def clause_payload(status: str, clause_type: str = "INCLUSION", **fields: Any) -> dict[str, Any]:
    return {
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


# Covers both clause types: an ELIGIBLE that evaluated no exclusion criterion would be capped.
ELIGIBLE_PAYLOAD = assessment_payload(
    "ELIGIBLE",
    [
        clause_payload("SATISFIED"),
        clause_payload(
            "SATISFIED",
            "EXCLUSION",
            criterion_text="Hemoglobin < 9 g/dL",
            patient_evidence="lab_results: Hemoglobin 13.1 g/dL",
        ),
    ],
)
# The model over-claims ELIGIBLE despite an unknown LVEF; the guardrail must cap it.
MISSING_LVEF_PAYLOAD = assessment_payload(
    "ELIGIBLE",
    [
        clause_payload("SATISFIED"),
        clause_payload(
            "UNKNOWN_NEEDS_LABS",
            criterion_text=LVEF_CRITERION,
            patient_evidence="Not documented in chart",
        ),
    ],
    [LVEF_FLAG],
)
