"""Operational liveness endpoint; deliberately unversioned (applied without API_V1_PREFIX)."""

from fastapi import APIRouter

from app.core.dependencies import SettingsDep
from app.schemas.health import HealthResponse

router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthResponse)
async def health(settings: SettingsDep) -> HealthResponse:
    """Liveness probe: reports process health only and deliberately does not touch the DB."""
    return HealthResponse(status="healthy", environment=settings.ENVIRONMENT)
