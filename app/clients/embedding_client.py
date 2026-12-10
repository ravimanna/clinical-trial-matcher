"""OpenAI embeddings for candidate-trial ranking (US-3.1).

Embeds any text on purpose: trial documents and patient queries must come from the same model
and dimensions for their distances to mean anything. What is embedded is decided by the pure
builders in `app/domain/candidate_trials.py`, never here. Requests go through
`RedactingOpenAIClient`, so every text is scrubbed of direct identifiers first (US-5.1); a trial
and a patient are scrubbed the same way, so their vectors stay comparable.

Batches are sent concurrently, at most `max_concurrent_batches` at a time, so embedding a whole
registry of charts for cohort screening (US-3.3) costs a few round trips rather than one per
batch.

Failures map to the shared OpenAI taxonomy (`app/clients/openai_errors.py`); an invalid
response is one whose vectors do not match the inputs in count or dimension.
"""

import asyncio
import logging
import time
from collections.abc import Sequence

from openai import APIConnectionError, APIResponseValidationError, APIStatusError

from app.clients.openai_errors import INVALID_RESPONSE, SOURCE_NAME, upstream_failure
from app.clients.redacting_openai_client import RedactingOpenAIClient
from app.core.config import get_settings
from app.core.embeddings import CRITERIA_EMBEDDING_DIMENSIONS
from app.core.exceptions import ExternalIntegrationError

logger = logging.getLogger(__name__)

# OpenAI caps the tokens of one embeddings request; 16 truncated trial documents stay under it.
EMBEDDING_BATCH_SIZE = 16
# Decision D-13: one bound on concurrent OpenAI calls for batch work.
MAX_CONCURRENT_BATCHES = 5


class EmbeddingClient:
    """Turns texts into fixed-dimension vectors via OpenAI, in batches, preserving input order."""

    def __init__(
        self,
        openai_client: RedactingOpenAIClient,
        *,
        model: str | None = None,
        batch_size: int = EMBEDDING_BATCH_SIZE,
        max_concurrent_batches: int = MAX_CONCURRENT_BATCHES,
    ) -> None:
        self._client = openai_client
        self._model = model or get_settings().OPENAI_EMBEDDING_MODEL
        self._batch_size = batch_size
        self._max_concurrent_batches = max_concurrent_batches

    @property
    def model(self) -> str:
        """The model behind every vector (stored with it, so a model change forces a refresh)."""
        return self._model

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in input order. Any failed batch fails the whole call."""
        if not texts:
            return []
        started = time.perf_counter()
        try:
            vectors = [vector for batch in await self._embed_batches(texts) for vector in batch]
        except ExternalIntegrationError as exc:
            logger.warning(
                "embeddings.failed",
                extra={
                    "embedding_model": self._model,
                    "embedding_input_count": len(texts),
                    "embedding_error_code": exc.error_code,
                    "embedding_latency_ms": _elapsed_ms(started),
                },
            )
            raise
        logger.info(
            "embeddings.completed",
            extra={
                "embedding_model": self._model,
                "embedding_input_count": len(texts),
                "embedding_latency_ms": _elapsed_ms(started),
            },
        )
        return vectors

    async def _embed_batches(self, texts: Sequence[str]) -> list[list[list[float]]]:
        """Every batch's vectors, in batch order, with bounded concurrency.

        Every batch is allowed to finish (no request is left running in the background), then the
        first failure in batch order is raised, so the same outage always reports the same way.
        """
        semaphore = asyncio.Semaphore(self._max_concurrent_batches)

        async def embed(batch: Sequence[str]) -> list[list[float]]:
            async with semaphore:
                return await self._embed_batch(batch)

        batches = [
            texts[start : start + self._batch_size]
            for start in range(0, len(texts), self._batch_size)
        ]
        results = await asyncio.gather(*(embed(batch) for batch in batches), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return [result for result in results if not isinstance(result, BaseException)]

    async def _embed_batch(self, batch: Sequence[str]) -> list[list[float]]:
        try:
            response = await self._client.create_embeddings(
                model=self._model, texts=batch, dimensions=CRITERIA_EMBEDDING_DIMENSIONS
            )
        except (APIConnectionError, APIStatusError) as exc:
            raise upstream_failure(exc) from exc
        except APIResponseValidationError as exc:
            raise _invalid_response() from exc

        # The SDK does not validate the body, so a malformed reply surfaces as missing fields.
        try:
            data = sorted(response.data, key=lambda item: item.index)
            valid = [item.index for item in data] == list(range(len(batch))) and all(
                len(item.embedding) == CRITERIA_EMBEDDING_DIMENSIONS for item in data
            )
        except (TypeError, AttributeError) as exc:
            raise _invalid_response() from exc
        if not valid:
            raise _invalid_response()
        return [list(item.embedding) for item in data]


def _invalid_response() -> ExternalIntegrationError:
    return ExternalIntegrationError(
        f"{SOURCE_NAME} returned embeddings that do not match the request.",
        error_code=INVALID_RESPONSE,
    )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)
