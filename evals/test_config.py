"""Settings (app/core/config.py): configuration that must be stated explicitly fails fast."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings

DEPLOYED = {"ENVIRONMENT": "production", "DATABASE_URL": "postgresql+asyncpg://app@db/app"}


def _load_settings() -> Settings:
    # _env_file=None: only the process environment counts, never the developer's .env.
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize("missing", sorted(DEPLOYED))
def test_settings_refuse_to_load_without_required_value(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    for name, value in DEPLOYED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(missing)

    with pytest.raises(ValidationError) as caught:
        _load_settings()

    assert [error["loc"] for error in caught.value.errors()] == [(missing,)]


def test_settings_load_when_required_values_are_given(monkeypatch: pytest.MonkeyPatch) -> None:
    # Negative control: the refusal above is about the missing value, not the environment.
    for name, value in DEPLOYED.items():
        monkeypatch.setenv(name, value)

    settings = _load_settings()

    assert (settings.ENVIRONMENT, settings.DATABASE_URL) == (
        DEPLOYED["ENVIRONMENT"],
        DEPLOYED["DATABASE_URL"],
    )
