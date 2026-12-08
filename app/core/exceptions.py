"""Semantic application exceptions.

These carry a human-readable `message` and a stable machine-readable `error_code`. They are
deliberately unaware of HTTP; `app/core/error_handlers.py` maps them to RFC 7807 responses.

Hierarchy (business-rule failures and upstream failures are siblings, never parent/child):

    AppError
    ├── DomainError                 400 — a business rule was violated
    │   └── ResourceNotFoundError   404 — a requested domain entity does not exist
    ├── PermissionDeniedError       403 — the actor's role may not perform this action
    └── ExternalIntegrationError    502 — an upstream system failed

Keeping them separate means `except DomainError:` in a service (e.g. a business-rule fallback)
can never accidentally swallow a ClinicalTrials.gov or LLM outage, nor a refused role.

`message` is returned to API clients verbatim: never put upstream response bodies, patient
free text, or other PHI in it. Chain the original cause with `raise ... from exc` instead.
"""


class AppError(Exception):
    """Base for all expected application failures; not raised directly."""

    default_error_code: str = "APP_ERROR"

    def __init__(self, message: str, error_code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code or self.default_error_code


class DomainError(AppError):
    """A business rule was violated or the request cannot be fulfilled as asked."""

    default_error_code = "DOMAIN_ERROR"


class ResourceNotFoundError(DomainError):
    """A requested domain entity does not exist."""

    default_error_code = "RESOURCE_NOT_FOUND"


class PermissionDeniedError(AppError):
    """The actor is identified, but their role may not perform this action."""

    default_error_code = "PERMISSION_DENIED"


class ExternalIntegrationError(AppError):
    """An upstream system (third-party API, LLM provider) failed or returned invalid data."""

    default_error_code = "EXTERNAL_INTEGRATION_ERROR"
