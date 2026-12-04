"""Structured JSON logging and its privacy rules (app/core/logging.py)."""

import json
import logging
import sys

import pytest

from app.core.logging import StructuredJsonFormatter, configure_logging, request_id_ctx
from app.schemas import PatientClinicalContext, TrialCriteriaContext
from evals.ctgov_fakes import ScriptedTransport
from evals.openai_fakes import ELIGIBLE_PAYLOAD, chat_completion_response, fake_reasoner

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
            "request.failed",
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


async def _reason_over_chart_with_debug_logging() -> None:
    patient = PatientClinicalContext(patient_id="SYNTH-PT-001", medications=[CHART_SENTINEL])
    trial = TrialCriteriaContext(nct_id="NCT09990001", brief_title="Synthetic", sex="ALL")
    transport = ScriptedTransport(chat_completion_response(ELIGIBLE_PAYLOAD))
    await fake_reasoner(transport).assess(trial, patient)


async def test_debug_logging_never_dumps_llm_request_payloads(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(debug=True)

    await _reason_over_chart_with_debug_logging()

    out = capsys.readouterr().out
    assert "clinical_reasoning.completed" in out  # our own logs still reach stdout
    assert CHART_SENTINEL not in out
    assert not logging.getLogger("openai._base_client").isEnabledFor(logging.DEBUG)
    assert logging.getLogger("app.clients").isEnabledFor(logging.DEBUG)


async def test_payload_check_detects_sdk_debug_logging(capsys: pytest.CaptureFixture[str]) -> None:
    # Negative control: without the floor, the SDK really does log the chart under DEBUG.
    configure_logging(debug=True)
    logging.getLogger("openai").setLevel(logging.DEBUG)

    await _reason_over_chart_with_debug_logging()

    assert CHART_SENTINEL in capsys.readouterr().out
