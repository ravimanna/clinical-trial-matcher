"""The redacting gateway to the AI provider (US-5.1): scrubbed on the wire, counted in the logs.

A real `AsyncOpenAI` over `httpx.MockTransport`, so what is asserted is the request body that
would have left the app.
"""

import json
import logging

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import BaseModel

from app.clients.redacting_openai_client import RedactingOpenAIClient
from app.core.pii_redaction import EMAIL_PLACEHOLDER, MRN_PLACEHOLDER, SSN_PLACEHOLDER
from evals.openai_fakes import TEST_OPENAI_BASE_URL, chat_completion_response, embedding_response

LOGGER = "app.clients.redacting_openai_client"
CHART = "Breast cancer; SSN 123-45-6789 and 987-65-4321; jane.doe@example.org; MRN: 778899"
SCRUBBED = (
    f"Breast cancer; SSN {SSN_PLACEHOLDER} and {SSN_PLACEHOLDER}; {EMAIL_PLACEHOLDER}; "
    f"MRN: {MRN_PLACEHOLDER}"
)
SECRETS = ("123-45-6789", "987-65-4321", "jane.doe@example.org", "778899")


class _Answer(BaseModel):
    verdict: str


def _gateway(*responses: httpx.Response) -> tuple[RedactingOpenAIClient, list[httpx.Request]]:
    sent: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return queue.pop(0)

    client = AsyncOpenAI(
        api_key="test-key",
        base_url=TEST_OPENAI_BASE_URL,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return RedactingOpenAIClient(client), sent


def _pii_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER and r.getMessage() == "pii.redacted"]


async def test_every_chat_message_is_scrubbed_before_it_is_sent() -> None:
    gateway, sent = _gateway(chat_completion_response({"verdict": "ok"}))

    completion = await gateway.parse_chat_completion(
        model="m",
        messages=[("system", "Judge the chart."), ("user", CHART)],
        response_format=_Answer,
        temperature=0,
    )

    body = json.loads(sent[0].content)
    assert [m["content"] for m in body["messages"]] == ["Judge the chart.", SCRUBBED]
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["model"] == "m"
    assert body["temperature"] == 0
    assert completion.choices[0].message.parsed == _Answer(verdict="ok")


async def test_every_embedding_input_is_scrubbed_before_it_is_sent() -> None:
    gateway, sent = _gateway(embedding_response([[0.1], [0.2]]))

    response = await gateway.create_embeddings(model="e", texts=[CHART, "clean"], dimensions=1)

    body = json.loads(sent[0].content)
    assert body["input"] == [SCRUBBED, "clean"]
    assert (body["model"], body["dimensions"], body["encoding_format"]) == ("e", 1, "float")
    assert [item.embedding for item in response.data] == [[0.1], [0.2]]


@pytest.mark.parametrize("request_kind", ["clinical_reasoning", "embedding"])
async def test_each_request_logs_counts_by_kind_and_never_the_values(
    caplog: pytest.LogCaptureFixture, request_kind: str
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    if request_kind == "clinical_reasoning":
        gateway, _ = _gateway(chat_completion_response({"verdict": "ok"}))
        await gateway.parse_chat_completion(
            model="m",
            messages=[("system", "call (555) 123-4567"), ("user", CHART)],
            response_format=_Answer,
            temperature=0,
        )
        expected_phone = 1
    else:
        gateway, _ = _gateway(embedding_response([[0.1]]))
        await gateway.create_embeddings(model="e", texts=[CHART], dimensions=1)
        expected_phone = 0

    (record,) = _pii_records(caplog)
    assert record.levelno == logging.INFO
    assert record.__dict__["pii_request_kind"] == request_kind
    counts = {
        key: record.__dict__[key]
        for key in ("pii_redacted_ssn", "pii_redacted_phone", "pii_redacted_email")
    }
    assert counts == {
        "pii_redacted_ssn": 2,
        "pii_redacted_phone": expected_phone,
        "pii_redacted_email": 1,
    }
    assert record.__dict__["pii_redacted_mrn"] == 1
    for secret in SECRETS:
        assert secret not in caplog.text


async def test_nothing_is_logged_when_nothing_was_found(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    gateway, _ = _gateway(chat_completion_response({"verdict": "ok"}), embedding_response([[0.1]]))

    await gateway.parse_chat_completion(
        model="m", messages=[("user", "ECOG 1")], response_format=_Answer, temperature=0
    )
    await gateway.create_embeddings(model="e", texts=["eGFR 68.5 mL/min"], dimensions=1)

    assert _pii_records(caplog) == []
