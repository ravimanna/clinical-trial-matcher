"""A trial's sites ordered by distance from one patient (US-3.2). Read-only: nothing is stored.

The patient's location is used only to compute distances: it is never logged, never returned,
and never sent to an AI provider. Zip-code centres are read from our own table, so no location
leaves the system.
"""

import logging
import time

from app.core.exceptions import ResourceNotFoundError
from app.domain.site_distance import (
    resolve_patient_location,
    select_nearby_sites,
    zip_codes_to_look_up,
)
from app.repositories.study_repository import StudyRepository
from app.repositories.synthetic_patient_repository import SyntheticPatientRepository
from app.repositories.zip_centroid_repository import ZipCentroidRepository
from app.schemas.study_site import (
    SITE_RADIUS_DEFAULT_MILES,
    LocationPrecision,
    PaginatedStudySitesResponse,
)

logger = logging.getLogger(__name__)


class StudySiteService:
    def __init__(
        self,
        study_repository: StudyRepository,
        synthetic_patient_repository: SyntheticPatientRepository,
        zip_centroid_repository: ZipCentroidRepository,
    ) -> None:
        self._studies = study_repository
        self._patients = synthetic_patient_repository
        self._zip_centroids = zip_centroid_repository

    async def list_study_sites(
        self,
        nct_id: str,
        *,
        patient_id: str,
        radius_miles: float = SITE_RADIUS_DEFAULT_MILES,
        recruiting_only: bool = True,
        limit: int = 20,
        offset: int = 0,
    ) -> PaginatedStudySitesResponse:
        started = time.perf_counter()
        patient = await self._patients.get_by_patient_id(patient_id)
        if patient is None:
            raise ResourceNotFoundError(f"Synthetic patient {patient_id} not found.")
        sites = await self._studies.list_sites(nct_id)
        if sites is None:
            raise ResourceNotFoundError(f"Study {nct_id} not found.")

        zip_centres = await self._zip_centroids.find_by_zip_codes(
            zip_codes_to_look_up(sites, patient.zip_code)
        )
        patient_location, patient_precision = resolve_patient_location(
            patient.latitude, patient.longitude, patient.zip_code, zip_centres
        )
        nearby = select_nearby_sites(
            sites,
            patient_location,
            radius_miles=radius_miles,
            recruiting_only=recruiting_only,
            zip_centres=zip_centres,
        )

        logger.info(
            "study_sites.listed",
            extra={
                "patient_id": patient_id,
                "nct_id": nct_id,
                "study_sites_scanned": len(sites),
                "study_sites_listed": len(nearby.sites),
                "study_sites_beyond_radius": nearby.beyond_radius_count,
                "study_sites_not_recruiting": nearby.not_recruiting_count,
                "study_sites_patient_location_known": nearby.patient_location_known,
                "study_sites_patient_location_precision": patient_precision,
                "study_sites_zip_centre_count": sum(
                    site.location_precision is LocationPrecision.ZIP_CENTRE for site in nearby.sites
                ),
                "study_sites_latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return PaginatedStudySitesResponse(
            items=nearby.sites[offset : offset + limit],
            total=len(nearby.sites),
            limit=limit,
            offset=offset,
            radius_miles=radius_miles,
            patient_location_known=nearby.patient_location_known,
            patient_location_precision=patient_precision,
            beyond_radius_count=nearby.beyond_radius_count,
            not_recruiting_count=nearby.not_recruiting_count,
        )
