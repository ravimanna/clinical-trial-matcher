import json
import logging
import sys
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import get_settings
from app.core.exceptions import DomainError, ExternalIntegrationError, ResourceNotFoundError
from app.core.logging import (
    THIRD_PARTY_LOG_LEVEL_FLOORS,
    StructuredJsonFormatter,
    configure_logging,
    request_id_ctx,
)
from app.core.middleware import REQUEST_ID_HEADER
from app.main import create_app
from app.schemas import PatientClinicalContext, TrialCriteriaContext
from evals.ctgov_fakes import ScriptedTransport
from evals.openai_fakes import ELIGIBLE_PAYLOAD, chat_completion_response, fake_reasoner


@pytest.fixture
def app() -> FastAPI:
    app = create_app()

    @app.get("/_test/not-found")
    async def not_found() -> None:
        raise ResourceNotFoundError("Trial NCT00000000 not found.")

    @app.get("/_test/upstream")
    async def upstream() -> None:
        raise ExternalIntegrationError("Registry API timed out.", error_code="REGISTRY_TIMEOUT")

    @app.get("/_test/domain")
    async def domain() -> None:
        raise DomainError("Patient profile is incomplete.")

    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    # raise_app_exceptions=False: Starlette re-raises after the 500 handler responds.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_health_returns_status_and_request_id(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"
    assert response.headers[REQUEST_ID_HEADER]


async def test_valid_inbound_request_id_is_propagated(client: httpx.AsyncClient) -> None:
    response = await client.get("/health", headers={REQUEST_ID_HEADER: "abc-123"})

    assert response.headers[REQUEST_ID_HEADER] == "abc-123"


async def test_unsafe_inbound_request_id_is_replaced(client: httpx.AsyncClient) -> None:
    response = await client.get("/health", headers={REQUEST_ID_HEADER: "bad id\twith spaces"})

    assert response.headers[REQUEST_ID_HEADER] != "bad id\twith spaces"
    assert len(response.headers[REQUEST_ID_HEADER]) == 32


@pytest.mark.parametrize(
    ("path", "status", "error_code"),
    [
        ("/_test/not-found", 404, "RESOURCE_NOT_FOUND"),
        ("/_test/upstream", 502, "REGISTRY_TIMEOUT"),
        ("/_test/domain", 400, "DOMAIN_ERROR"),
        ("/_test/boom", 500, "INTERNAL_SERVER_ERROR"),
        ("/does-not-exist", 404, "HTTP_404"),
    ],
)
async def test_errors_render_as_problem_details(
    client: httpx.AsyncClient, path: str, status: int, error_code: str
) -> None:
    response = await client.get(path, headers={REQUEST_ID_HEADER: "req-1"})
    body = response.json()

    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers[REQUEST_ID_HEADER] == "req-1"
    assert set(body) == {"type", "title", "status", "error_code", "detail", "request_id"}
    assert body["status"] == status
    assert body["error_code"] == error_code
    assert body["request_id"] == "req-1"


async def test_unhandled_error_does_not_leak_internals(client: httpx.AsyncClient) -> None:
    response = await client.get("/_test/boom")

    assert "secret internal detail" not in response.text


@pytest.fixture
def debug_enabled(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DEBUG", "true")
    get_settings.cache_clear()
    yield
    # Runs before monkeypatch restores DEBUG, so the next get_settings() re-reads it.
    get_settings.cache_clear()


async def test_debug_mode_still_hides_internals(debug_enabled: None) -> None:
    # Starlette's debug mode would replace the 500 handler with an HTML traceback page.
    app = create_app()

    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    assert get_settings().DEBUG is True
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/_test/boom")

    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    assert "secret internal detail" not in response.text
    assert "Traceback" not in response.text


# A clinical value carried by an exception message, as SQLAlchemy and asyncpg errors do. Source
# lines appear in logged stack frames, so it is only ever referenced by name below.
CLINICAL_VALUE = "HER2 POSITIVE; Hemoglobin 13.1"


def _save_chart() -> None:
    try:
        raise ValueError(CLINICAL_VALUE)
    except ValueError as exc:
        raise RuntimeError(f"Saving chart failed: {CLINICAL_VALUE}") from exc


def _unhandled_exception_record() -> logging.LogRecord:
    try:
        _save_chart()
    except RuntimeError:
        return logging.LogRecord(
            "app.http",
            logging.ERROR,
            __file__,
            1,
            "request.unhandled_exception",
            None,
            sys.exc_info(),
        )
    raise AssertionError("_save_chart() must raise")


def test_exception_log_keeps_types_and_frames_but_no_messages() -> None:
    line = StructuredJsonFormatter().format(_unhandled_exception_record())

    payload = json.loads(line)
    assert CLINICAL_VALUE not in line
    assert "exception" not in payload
    assert payload["exception_type"] == "builtins.RuntimeError"
    assert payload["exception_chain"] == ["builtins.ValueError"]
    assert "_save_chart" in payload["exception_stack"]


def test_exception_messages_are_logged_only_when_enabled() -> None:
    # Negative control: the same record does leak the value when messages are switched on.
    formatter = StructuredJsonFormatter(include_exception_messages=True)

    assert CLINICAL_VALUE in formatter.format(_unhandled_exception_record())


def test_formatter_emits_single_line_json_with_extras() -> None:
    record = logging.LogRecord("app.test", logging.INFO, __file__, 1, "hello\nworld", None, None)
    record.nct_id = "NCT01234567"
    record.level = "spoofed"  # extras must not override the envelope
    token = request_id_ctx.set("req-42")
    try:
        line = StructuredJsonFormatter().format(record)
    finally:
        request_id_ctx.reset(token)

    payload = json.loads(line)
    assert "\n" not in line
    assert payload["level"] == "INFO"
    assert payload["request_id"] == "req-42"
    assert payload["message"] == "hello\nworld"
    assert payload["nct_id"] == "NCT01234567"
    assert {"timestamp_utc", "logger"} <= payload.keys()


# --- Third-party payload loggers --------------------------------------------------------------

# A chart value that the OpenAI SDK would copy into its DEBUG "Request options" log line.
CHART_SENTINEL = "Synthetic-chart-sentinel-7Q"


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """configure_logging() rewires the root logger; put it back so later tests are unaffected."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    saved_floors = {name: logging.getLogger(name).level for name in THIRD_PARTY_LOG_LEVEL_FLOORS}
    yield
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)
    for name, level in saved_floors.items():
        logging.getLogger(name).setLevel(level)


async def _reason_over_chart_with_debug_logging() -> None:
    patient = PatientClinicalContext(patient_id="SYNTH-PT-001", medications=[CHART_SENTINEL])
    trial = TrialCriteriaContext(nct_id="NCT09990001", brief_title="Synthetic", sex="ALL")
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))
    await fake_reasoner(transport).assess(trial, patient)


async def test_debug_logging_never_dumps_llm_request_payloads(
    restore_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging(debug=True)

    await _reason_over_chart_with_debug_logging()

    out = capsys.readouterr().out
    assert "clinical_reasoning.completed" in out  # our own logs still reach stdout
    assert CHART_SENTINEL not in out
    assert not logging.getLogger("openai._base_client").isEnabledFor(logging.DEBUG)
    assert logging.getLogger("app.clients").isEnabledFor(logging.DEBUG)


async def test_payload_check_detects_sdk_debug_logging(
    restore_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    # Negative control: without the floor, the SDK really does log the chart under DEBUG.
    configure_logging(debug=True)
    logging.getLogger("openai").setLevel(logging.DEBUG)

    await _reason_over_chart_with_debug_logging()

    assert CHART_SENTINEL in capsys.readouterr().out
