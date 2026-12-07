from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["local", "test", "development", "staging", "production"]


class Settings(BaseSettings):
    """Application configuration sourced from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    APP_NAME: str = "clinical-trial-matcher"
    # Required, with no defaults: a deployment that forgot them would otherwise run as "local"
    # (logging full exception messages, which can carry clinical values) against a database URL
    # holding the well-known development password. Missing either one fails startup.
    ENVIRONMENT: Environment
    DEBUG: bool = False
    DATABASE_URL: str
    HTTP_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0)
    CTGOV_BASE_URL: str = "https://clinicaltrials.gov/api/v2"
    CENSUS_GAZETTEER_BASE_URL: str = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer"
    # Empty by default so tests and non-LLM endpoints run without credentials.
    OPENAI_API_KEY: SecretStr = SecretStr("")
    # gpt-4o, not gpt-4o-mini: mini misread recorded results into false Ineligible verdicts that
    # no prompt wording fixed (US-2.3 Decisions, decision D-15). Switching re-judges stored AI
    # verdicts on the next cohort screening, since reuse requires the configured model.
    OPENAI_ELIGIBILITY_MODEL: str = "gpt-4o"
    # Trial criteria and patient queries must share one model: distances across models are
    # meaningless, so a change here re-embeds every trial on the next refresh.
    OPENAI_EMBEDDING_MODEL: str = "text-embedding-3-small"
    # Per attempt. Long trials need a long answer: a 31-item follow-up took ~40 s with
    # gpt-4o-mini and timed out at 30 s. Worst case per call is this x (1 + OPENAI_MAX_RETRIES).
    OPENAI_TIMEOUT_SECONDS: float = Field(default=120.0, gt=0)
    # The SDK's own bounded exponential backoff (timeouts, 429, 5xx) before a call is reported.
    OPENAI_MAX_RETRIES: int = Field(default=2, ge=0, le=5)


@lru_cache
def get_settings() -> Settings:
    # Required fields come from the environment / .env, which the type checker cannot see.
    return Settings()  # pyright: ignore[reportCallIssue]
