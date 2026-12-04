"""Upstream client lifetime (app/core/upstream_clients.py)."""

from contextlib import AsyncExitStack

from pydantic import SecretStr

from app.core.config import get_settings
from app.core.upstream_clients import open_upstream_clients


async def test_without_api_key_openai_is_absent_and_http_closes_with_the_stack() -> None:
    settings = get_settings().model_copy(update={"OPENAI_API_KEY": SecretStr("")})

    async with AsyncExitStack() as stack:
        clients = await open_upstream_clients(settings, stack)
        assert clients.openai is None
        assert not clients.http.is_closed

    assert clients.http.is_closed


async def test_with_api_key_both_clients_open_and_close_with_the_stack() -> None:
    settings = get_settings().model_copy(update={"OPENAI_API_KEY": SecretStr("sk-synthetic")})

    async with AsyncExitStack() as stack:
        clients = await open_upstream_clients(settings, stack)
        assert clients.openai is not None
        assert clients.openai.max_retries == settings.OPENAI_MAX_RETRIES

    assert clients.http.is_closed
