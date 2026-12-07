"""EmbeddingClient (US-3.1) against a scripted OpenAI transport: no network."""

import json
import logging

import httpx
import pytest

from app.core.embeddings import CRITERIA_EMBEDDING_DIMENSIONS
from app.core.exceptions import ExternalIntegrationError
from evals.ctgov_fakes import ScriptedTransport
from evals.openai_fakes import (
    TEST_EMBEDDING_MODEL,
    EmbeddingTransport,
    embedding_response,
    fake_embedding_client,
    keyword_vector,
    openai_error_response,
)

UPSTREAM_SECRET = "upstream-body-must-not-leak"


async def test_vectors_come_back_in_input_order_with_a_pinned_request() -> None:
    transport = EmbeddingTransport()

    vectors = await fake_embedding_client(transport).embed_texts(["lung", "breast"])

    assert vectors == [keyword_vector("lung"), keyword_vector("breast")]
    [request] = transport.requests
    assert request.url.path.endswith("/embeddings")
    assert json.loads(request.content) == {
        "model": TEST_EMBEDDING_MODEL,
        "input": ["lung", "breast"],
        "dimensions": CRITERIA_EMBEDDING_DIMENSIONS,
        "encoding_format": "float",
    }


async def test_out_of_order_items_are_reordered_by_index() -> None:
    first, second = keyword_vector("lung"), keyword_vector("breast")
    response = embedding_response([second, first])
    body = response.json()
    body["data"][0]["index"], body["data"][1]["index"] = 1, 0

    vectors = await fake_embedding_client(
        ScriptedTransport(httpx.Response(200, json=body))
    ).embed_texts(["lung", "breast"])

    assert vectors == [first, second]


async def test_inputs_are_sent_in_batches() -> None:
    transport = EmbeddingTransport()

    vectors = await fake_embedding_client(transport, batch_size=2).embed_texts(["a", "b", "c"])

    assert len(vectors) == 3
    assert transport.inputs == [["a", "b"], ["c"]]


async def test_no_texts_means_no_request() -> None:
    transport = EmbeddingTransport()

    assert await fake_embedding_client(transport).embed_texts([]) == []
    assert transport.requests == []


@pytest.mark.parametrize(
    ("step", "expected_code"),
    [
        (httpx.ReadTimeout("timed out"), "OPENAI_UNAVAILABLE"),
        (httpx.ConnectError("refused"), "OPENAI_UNAVAILABLE"),
        (openai_error_response(500, "server_error", UPSTREAM_SECRET), "OPENAI_UNAVAILABLE"),
        (openai_error_response(429, "rate_limit_exceeded", UPSTREAM_SECRET), "OPENAI_UNAVAILABLE"),
        (
            openai_error_response(429, "insufficient_quota", UPSTREAM_SECRET),
            "OPENAI_REQUEST_REJECTED",
        ),
        (openai_error_response(401, "invalid_api_key", UPSTREAM_SECRET), "OPENAI_REQUEST_REJECTED"),
        (embedding_response([keyword_vector("x")]), "OPENAI_INVALID_RESPONSE"),  # 1 of 2
        (embedding_response([[0.1] * 3, [0.1] * 3]), "OPENAI_INVALID_RESPONSE"),  # wrong size
        (httpx.Response(200, json={"unexpected": True}), "OPENAI_INVALID_RESPONSE"),
    ],
    ids=[
        "timeout",
        "connect-error",
        "http-500",
        "http-429-rate-limit",
        "http-429-quota",
        "http-401",
        "wrong-count",
        "wrong-dimensions",
        "malformed",
    ],
)
async def test_upstream_failures_map_to_external_integration_error(
    step: httpx.Response | Exception, expected_code: str
) -> None:
    with pytest.raises(ExternalIntegrationError) as caught:
        await fake_embedding_client(ScriptedTransport(step)).embed_texts(["a", "b"])

    assert caught.value.error_code == expected_code
    assert caught.value.message.startswith("OpenAI ")
    assert ("rejected" in caught.value.message) == (expected_code == "OPENAI_REQUEST_REJECTED")
    assert UPSTREAM_SECRET not in caught.value.message


async def test_logs_carry_counts_and_codes_but_never_the_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="app.clients.embedding_client")
    secret_text = "HER2-positive breast cancer stage IIIA"
    transport = EmbeddingTransport(keyword_vector, openai_error_response(500, "e", "e"))
    client = fake_embedding_client(transport)

    with pytest.raises(ExternalIntegrationError):
        await client.embed_texts([secret_text])
    await client.embed_texts([secret_text])

    failed, completed = [r for r in caplog.records if r.name == "app.clients.embedding_client"]
    assert (failed.message, completed.message) == ("embeddings.failed", "embeddings.completed")
    assert failed.__dict__["embedding_error_code"] == "OPENAI_UNAVAILABLE"
    assert completed.__dict__["embedding_input_count"] == 1
    for record in caplog.records:
        assert secret_text not in json.dumps(record.__dict__, default=str)
