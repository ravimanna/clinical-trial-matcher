"""The fake AI provider that black-box (acceptance) tests install through dependency overrides."""

import pytest
from openai import AsyncOpenAI

from app.core.dependencies import _get_openai_client
from evals.openai_fakes import (
    ELIGIBLE_PAYLOAD,
    EmbeddingTransport,
    PatientKeyedChatTransport,
    fake_openai_provider,
)


def _installed_client(overrides: dict) -> AsyncOpenAI:
    # Only the raw SDK client is replaced, so every factory and wrapper above it still runs.
    assert set(overrides) == {_get_openai_client}
    client = overrides[_get_openai_client]()
    assert isinstance(client, AsyncOpenAI)
    return client


async def test_fake_provider_routes_embeddings_and_chat_to_their_transports() -> None:
    chat = PatientKeyedChatTransport(default=ELIGIBLE_PAYLOAD)
    embeddings = EmbeddingTransport()
    client = _installed_client(fake_openai_provider(chat=chat, embeddings=embeddings))

    await client.embeddings.create(model="m", input=["chart text"])
    await client.chat.completions.create(
        model="m", messages=[{"role": "user", "content": '{"patient_id": "SYNTH-PT-001"}'}]
    )

    assert embeddings.inputs == [["chart text"]]
    assert chat.keys == ["SYNTH-PT-001"]


async def test_fake_provider_refuses_a_call_it_was_not_given_a_transport_for() -> None:
    client = _installed_client(fake_openai_provider(embeddings=EmbeddingTransport()))
    with pytest.raises(Exception) as refused:
        await client.chat.completions.create(model="m", messages=[{"role": "user", "content": "x"}])
    # The SDK wraps transport errors in its own connection error; the cause says what happened.
    assert "no fake chat transport" in str(refused.value.__cause__)
