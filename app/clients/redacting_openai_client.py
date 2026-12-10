"""The one door to the AI provider: every text is scrubbed of direct identifiers first (US-5.1).

`LLMClinicalReasoner` and `EmbeddingClient` take this gateway, never a raw `AsyncOpenAI`, and it
exposes only the two calls the app makes, each taking plain text so nothing reaches the provider
unscrubbed. `evals/test_architecture_guardrails.py` proves no other module calls the SDK.

Redaction never blocks a request: it replaces and continues, and logs how many identifiers of
each kind it removed (never their values). SDK exceptions propagate unchanged, so each client
keeps mapping them to its own upstream failure codes.
"""

import logging
from collections.abc import Sequence
from typing import Literal, TypeVar

from openai import AsyncOpenAI
from openai.types import CreateEmbeddingResponse
from openai.types.chat import ChatCompletionMessageParam, ParsedChatCompletion
from pydantic import BaseModel

from app.core.pii_redaction import PiiRedaction, redact_pii

logger = logging.getLogger(__name__)

ChatRole = Literal["system", "user", "assistant"]
RequestKind = Literal["clinical_reasoning", "embedding"]
ResponseT = TypeVar("ResponseT", bound=BaseModel)


class RedactingOpenAIClient:
    """Wraps the SDK client so that only scrubbed text is ever sent."""

    def __init__(self, openai_client: AsyncOpenAI) -> None:
        self._client = openai_client

    async def parse_chat_completion(
        self,
        *,
        model: str,
        messages: Sequence[tuple[ChatRole, str]],
        response_format: type[ResponseT],
        temperature: float,
    ) -> ParsedChatCompletion[ResponseT]:
        """A structured-output chat completion over the scrubbed `(role, text)` messages."""
        redaction = _redact([text for _, text in messages], "clinical_reasoning")
        scrubbed: list[ChatCompletionMessageParam] = [
            _message(role, text) for (role, _), text in zip(messages, redaction.texts, strict=True)
        ]
        return await self._client.chat.completions.parse(
            model=model,
            messages=scrubbed,
            response_format=response_format,
            temperature=temperature,
        )

    async def create_embeddings(
        self, *, model: str, texts: Sequence[str], dimensions: int
    ) -> CreateEmbeddingResponse:
        """One embedding per scrubbed text, in input order."""
        redaction = _redact(texts, "embedding")
        return await self._client.embeddings.create(
            model=model,
            input=list(redaction.texts),
            dimensions=dimensions,
            encoding_format="float",
        )


def _redact(texts: Sequence[str], request_kind: RequestKind) -> PiiRedaction:
    redaction = redact_pii(texts)
    if redaction.found:
        logger.info(
            "pii.redacted",
            extra={
                "pii_request_kind": request_kind,
                "pii_redacted_ssn": redaction.ssn,
                "pii_redacted_phone": redaction.phone,
                "pii_redacted_email": redaction.email,
                "pii_redacted_mrn": redaction.mrn,
            },
        )
    return redaction


def _message(role: ChatRole, content: str) -> ChatCompletionMessageParam:
    if role == "system":
        return {"role": "system", "content": content}
    if role == "user":
        return {"role": "user", "content": content}
    return {"role": "assistant", "content": content}
