"""Path and query parameter aliases shared by routers, so one identifier validates one way.

Lengths mirror the database columns: oversized input is a 422, never a database error. A
malformed identifier is likewise invalid input (422), never a "not found".
"""

from typing import Annotated

from fastapi import Path, Query

from app.schemas.study import NCT_ID_MAX_LENGTH, NCT_ID_PATTERN
from app.schemas.synthetic_patient import (
    SYNTHETIC_PATIENT_ID_MAX_LENGTH,
    SYNTHETIC_PATIENT_ID_PATTERN,
)

NctIdPath = Annotated[str, Path(pattern=NCT_ID_PATTERN, max_length=NCT_ID_MAX_LENGTH)]
NctIdQuery = Annotated[str | None, Query(pattern=NCT_ID_PATTERN, max_length=NCT_ID_MAX_LENGTH)]
PatientIdPath = Annotated[str, Path(max_length=SYNTHETIC_PATIENT_ID_MAX_LENGTH)]
PatientIdRequiredQuery = Annotated[
    str, Query(pattern=SYNTHETIC_PATIENT_ID_PATTERN, max_length=SYNTHETIC_PATIENT_ID_MAX_LENGTH)
]
PatientIdQuery = Annotated[
    str | None,
    Query(pattern=SYNTHETIC_PATIENT_ID_PATTERN, max_length=SYNTHETIC_PATIENT_ID_MAX_LENGTH),
]
