"""The fake ClinicalTrials.gov that black-box (acceptance) tests install through DI overrides."""

import asyncio

import httpx
import pytest

from app.clients import ClinicalTrialsClient
from app.clients.clinical_trials import BACKOFF_BASE_SECONDS
from app.core.dependencies import _get_clinical_trials_client
from evals.ctgov_fakes import (
    TEST_BASE_URL,
    ScriptedTransport,
    ctgov_page,
    ctgov_study,
    fake_ctgov_provider,
)


def _installed_client(overrides: dict) -> ClinicalTrialsClient:
    # Only the client factory is replaced, so the services and repositories above it still run.
    assert set(overrides) == {_get_clinical_trials_client}
    client = overrides[_get_clinical_trials_client]()
    assert isinstance(client, ClinicalTrialsClient)
    return client


async def test_fake_provider_serves_the_scripted_studies_through_a_real_client() -> None:
    transport = ScriptedTransport(ctgov_page(ctgov_study("NCT90000001")))
    client = _installed_client(fake_ctgov_provider(transport))

    studies = await client.fetch_studies(condition="Breast Cancer")

    assert [study.nct_id for study in studies] == ["NCT90000001"]
    assert [str(request.url.copy_with(query=None)) for request in transport.requests] == [
        f"{TEST_BASE_URL}/studies"
    ]


async def test_fake_provider_retries_without_waiting() -> None:
    transport = ScriptedTransport(httpx.Response(503), ctgov_page(ctgov_study("NCT90000001")))
    client = _installed_client(fake_ctgov_provider(transport))

    # A real backoff would sleep BACKOFF_BASE_SECONDS before the retry; the fake's sleep is zero.
    async with asyncio.timeout(BACKOFF_BASE_SECONDS / 2):
        studies = await client.fetch_studies()

    assert len(transport.requests) == 2
    assert [study.nct_id for study in studies] == ["NCT90000001"]


async def test_fake_provider_refuses_a_request_it_was_not_scripted_for() -> None:
    client = _installed_client(fake_ctgov_provider(ScriptedTransport()))
    with pytest.raises(AssertionError, match="transport script exhausted"):
        await client.fetch_studies()
