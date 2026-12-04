"""Synthetic patient profile building: scenario templates and the deterministic builder."""

from app.domain.synthetic_patient_profiles.builder import build_profiles
from app.domain.synthetic_patient_profiles.catalog import MIXED, SCENARIOS

__all__ = ["MIXED", "SCENARIOS", "build_profiles"]
