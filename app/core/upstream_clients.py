"""Long-lived upstream clients, opened once per application lifetime by `app.main.lifespan`."""

from contextlib import AsyncExitStack
from dataclasses import dataclass

import httpx
from openai import AsyncOpenAI

from app.core.config import Settings


@dataclass(frozen=True)
class UpstreamClients:
    """One pooled client per upstream; `openai` is None when no API key is configured."""

    http: httpx.AsyncClient
    openai: AsyncOpenAI | None


async def open_upstream_clients(settings: Settings, stack: AsyncExitStack) -> UpstreamClients:
    """Open every upstream client on `stack`, which closes them (and their pools) on exit."""
    http = await stack.enter_async_context(httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS))
    # AsyncOpenAI refuses to construct without a key, so it is optional: without one, only
    # LLM-backed evaluations fail (502 OPENAI_UNAVAILABLE); everything else still runs.
    api_key = settings.OPENAI_API_KEY.get_secret_value()
    openai = (
        await stack.enter_async_context(
            AsyncOpenAI(
                api_key=api_key,
                timeout=settings.OPENAI_TIMEOUT_SECONDS,
                max_retries=settings.OPENAI_MAX_RETRIES,
            )
        )
        if api_key
        else None
    )
    return UpstreamClients(http=http, openai=openai)
