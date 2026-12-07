"""The OpenAI upstream failure taxonomy, shared by every client that calls OpenAI.

Retries are the SDK's own bounded exponential backoff (`max_retries` on the injected
`AsyncOpenAI`); anything that still fails maps to exactly one of three codes:

- `OPENAI_UNAVAILABLE`: timeouts, connection errors, 5xx, and transient 429 rate limits.
- `OPENAI_REQUEST_REJECTED`: non-retryable statuses (auth, bad request, exhausted quota).
- `OPENAI_INVALID_RESPONSE`: output that is unusable (each client decides what that means).

Messages never carry the upstream body; callers chain the SDK exception with `from`.
"""

from openai import APIConnectionError, APIStatusError, InternalServerError, RateLimitError

from app.core.exceptions import ExternalIntegrationError

SOURCE_NAME = "OpenAI"
UNAVAILABLE = "OPENAI_UNAVAILABLE"
REQUEST_REJECTED = "OPENAI_REQUEST_REJECTED"
INVALID_RESPONSE = "OPENAI_INVALID_RESPONSE"
# OpenAI also answers 429 when the account is out of credit; retrying that can never succeed.
_PERMANENT_RATE_LIMIT_CODE = "insufficient_quota"


def classify_status_error(exc: APIStatusError) -> str:
    if isinstance(exc, InternalServerError):
        return UNAVAILABLE
    if isinstance(exc, RateLimitError):
        return REQUEST_REJECTED if exc.code == _PERMANENT_RATE_LIMIT_CODE else UNAVAILABLE
    return REQUEST_REJECTED


def upstream_failure(exc: APIConnectionError | APIStatusError) -> ExternalIntegrationError:
    """The error for a call that never produced a usable HTTP response."""
    if isinstance(exc, APIConnectionError):  # includes APITimeoutError
        return ExternalIntegrationError(
            f"{SOURCE_NAME} was unreachable or timed out.", error_code=UNAVAILABLE
        )
    error_code = classify_status_error(exc)
    outcome = "was unavailable" if error_code == UNAVAILABLE else "rejected the request"
    return ExternalIntegrationError(
        f"{SOURCE_NAME} {outcome} (HTTP {exc.status_code}).", error_code=error_code
    )


def not_configured() -> ExternalIntegrationError:
    """The error for a call that needs OpenAI when `OPENAI_API_KEY` is unset."""
    return ExternalIntegrationError(
        f"{SOURCE_NAME} is not configured (OPENAI_API_KEY is unset).", error_code=UNAVAILABLE
    )
