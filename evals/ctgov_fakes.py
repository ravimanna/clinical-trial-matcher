"""Offline ClinicalTrials.gov v2 fakes shared by the client, service, and router evals.

`ScriptedTransport` plugs into `httpx.MockTransport`, so no test ever reaches the network;
`SleepSpy` replaces `asyncio.sleep` so retry backoff is instant and its delays are assertable.
All study content is synthetic (fake NCT IDs, `example.org` contacts).
"""

from collections.abc import Callable
from typing import Any

import httpx

from app.clients import ClinicalTrialsClient
from app.core.dependencies import _get_clinical_trials_client

TEST_BASE_URL = "https://ctgov.test/api/v2"

Step = httpx.Response | Exception


class SleepSpy:
    """Zero-delay stand-in for asyncio.sleep that records each requested backoff."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


class ScriptedTransport:
    """Serves the given responses or raises the given exceptions in order; records requests."""

    def __init__(self, *steps: Step, repeat_last: bool = False) -> None:
        self._steps = list(steps)
        self._repeat_last = repeat_last
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self._steps:
            raise AssertionError("transport script exhausted: unexpected extra request")
        # With repeat_last, the final step is served forever (e.g. a persistent outage).
        keep = self._repeat_last and len(self._steps) == 1
        step = self._steps[0] if keep else self._steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    def enqueue(self, *steps: Step, repeat_last: bool = False) -> None:
        """Script further steps, e.g. after an app fixture has already captured this transport."""
        self._steps.extend(steps)
        self._repeat_last = repeat_last

    def as_mock(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def ctgov_location(facility: str, city: str = "Boston", **fields: Any) -> dict[str, Any]:
    """A v2 `contactsLocationsModule.locations[]` entry."""
    return {
        "facility": facility,
        "city": city,
        "state": "Massachusetts",
        "country": "United States",
    } | fields


def ctgov_study(
    nct_id: str, *, locations: list[dict[str, Any]] | None = None, **eligibility: Any
) -> dict[str, Any]:
    """A minimal-but-realistic v2 study; `eligibility` overrides `eligibilityModule` keys."""
    return {
        "protocolSection": {
            "identificationModule": {"nctId": nct_id, "briefTitle": f"Synthetic Study {nct_id}"},
            "statusModule": {"overallStatus": "RECRUITING"},
            "designModule": {"phases": ["PHASE2"]},
            "conditionsModule": {"conditions": ["Breast Cancer"]},
            "armsInterventionsModule": {"interventions": [{"type": "DRUG", "name": "Drug X"}]},
            "eligibilityModule": {
                "eligibilityCriteria": "Inclusion Criteria:\n* ECOG 0-1",
                "sex": "FEMALE",
                "minimumAge": "18 Years",
                "maximumAge": "75 Years",
            }
            | eligibility,
            "contactsLocationsModule": {"locations": locations or []},
        }
    }


def ctgov_page(*studies: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"studies": list(studies)})


def fake_ctgov_client(transport: ScriptedTransport, sleep_spy: SleepSpy) -> ClinicalTrialsClient:
    """A real ClinicalTrialsClient whose HTTP layer is the scripted transport.

    The underlying AsyncClient holds no sockets (MockTransport), so it needs no explicit close.
    """
    http_client = httpx.AsyncClient(transport=transport.as_mock())
    return ClinicalTrialsClient(http_client, base_url=TEST_BASE_URL, sleep_fn=sleep_spy)


def fake_ctgov_provider(
    transport: ScriptedTransport,
) -> dict[Callable[..., Any], Callable[[], Any]]:
    """Dependency overrides that put a fake ClinicalTrials.gov behind the app, for black-box tests.

    A real ClinicalTrialsClient runs over the scripted transport with zero-delay retries, so
    `POST /api/v1/studies/ingest` and anything else that fetches studies use it. Pass the result
    to `api_client(...)`; acceptance tests then never name an `app/` symbol.
    """
    client = fake_ctgov_client(transport, SleepSpy())
    return {_get_clinical_trials_client: lambda: client}
