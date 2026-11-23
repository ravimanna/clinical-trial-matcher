from functools import lru_cache
from typing import Literal

from pydantic import Field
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
    ENVIRONMENT: Environment = "local"
    DEBUG: bool = False
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres_dev_password@localhost:5432/app_db"
    HTTP_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0)
    CTGOV_BASE_URL: str = "https://clinicaltrials.gov/api/v2"


@lru_cache
def get_settings() -> Settings:
    return Settings()
