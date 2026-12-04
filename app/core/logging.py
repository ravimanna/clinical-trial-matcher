import json
import logging
import sys
import traceback
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

_NO_REQUEST_ID = "-"

# ContextVar (not thread-local) so each asyncio task carries its own request correlation ID.
request_id_ctx: ContextVar[str] = ContextVar("request_id", default=_NO_REQUEST_ID)

# Attributes every LogRecord carries; anything else on the record came from `extra={...}`.
_STANDARD_RECORD_ATTRS: frozenset[str] = frozenset(
    vars(logging.LogRecord("", logging.INFO, "", 0, "", None, None))
) | {"message", "asctime", "taskName", "color_message"}  # color_message: uvicorn ANSI dup


def _extract_extra_fields(record: logging.LogRecord) -> dict[str, Any]:
    return {
        key: value
        for key, value in vars(record).items()
        if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_")
    }


# Bounds the walk over __cause__/__context__, which can in principle be cyclic.
_MAX_EXCEPTION_CHAIN = 10


def _exception_chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in chain and len(chain) < _MAX_EXCEPTION_CHAIN:
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def _qualified_type(exc: BaseException) -> str:
    return f"{type(exc).__module__}.{type(exc).__qualname__}"


def _redacted_exception_fields(exc: BaseException) -> dict[str, Any]:
    """Exception types and stack frames, without any exception message.

    Messages routinely carry data: SQLAlchemy errors embed the statement's bound parameters,
    and drivers quote the offending value ("invalid input ... 'HER2 POSITIVE'"). Frames only
    show source lines, never local values, so they are safe to log.
    """
    chain = _exception_chain(exc)
    return {
        "exception_type": _qualified_type(exc),
        "exception_chain": [_qualified_type(cause) for cause in chain[1:]],
        # Outermost first: the request path, then where each underlying failure originated.
        "exception_stack": "\n".join(
            f"{_qualified_type(link)}:\n{''.join(traceback.format_tb(link.__traceback__))}"
            for link in chain
        ),
    }


class StructuredJsonFormatter(logging.Formatter):
    """Render each log record as a single-line JSON object.

    Exception messages are omitted unless `include_exception_messages` is set (local
    development only): they can contain clinical values, and stdout logs leave the service.
    """

    def __init__(self, *, include_exception_messages: bool = False) -> None:
        super().__init__()
        self._include_exception_messages = include_exception_messages

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp_utc": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id_ctx.get(),
            "message": record.getMessage(),
        }
        # Core fields win over caller-supplied extras so the envelope stays trustworthy.
        for key, value in _extract_extra_fields(record).items():
            payload.setdefault(key, value)
        if record.exc_info and record.exc_info[1] is not None:
            if self._include_exception_messages:
                payload["exception"] = self.formatException(record.exc_info)
            else:
                payload.update(_redacted_exception_fields(record.exc_info[1]))
        return json.dumps(payload, default=str, ensure_ascii=False)


# Third-party loggers that write raw request/response data at DEBUG, with the most verbose level
# each may use even when DEBUG=true. The OpenAI SDK logs every request's full JSON body (the
# patient chart sent for reasoning) and httpcore traces wire-level traffic; httpx at INFO logs
# only method, URL, and status, which carry no chart data.
THIRD_PARTY_LOG_LEVEL_FLOORS: dict[str, int] = {
    "openai": logging.WARNING,
    "httpcore": logging.WARNING,
    "httpx": logging.INFO,
}


def _floor_third_party_loggers(root_level: int) -> None:
    for name, floor in THIRD_PARTY_LOG_LEVEL_FLOORS.items():
        logging.getLogger(name).setLevel(max(root_level, floor))


def configure_logging(debug: bool, *, include_exception_messages: bool = False) -> None:
    """Route all application and server logs (uvicorn's too) to stdout as structured JSON."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        StructuredJsonFormatter(include_exception_messages=include_exception_messages)
    )

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    # DEBUG is for our own code; it must never turn on payload dumps in libraries.
    _floor_third_party_loggers(root.level)

    # Uvicorn installs its own plain-text handlers; funnel them through the JSON root handler.
    for name in ("uvicorn", "uvicorn.error"):
        server_logger = logging.getLogger(name)
        server_logger.handlers.clear()
        server_logger.propagate = True

    # The request middleware emits a richer structured access log, so silence the duplicate.
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.handlers.clear()
    access_logger.propagate = False
