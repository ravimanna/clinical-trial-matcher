"""The application clock."""

from datetime import UTC, datetime


def utc_now() -> datetime:
    """Timezone-aware current UTC time.

    Used instead of Postgres now(), which returns the transaction start time: every row written
    in one transaction would otherwise share a single timestamp.
    """
    return datetime.now(UTC)
