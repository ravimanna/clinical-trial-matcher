"""Normalized ingestion records and the fill-only-missing rule (app/schemas/ingestion.py)."""

from app.core.hashing import facility_canonical_key
from app.schemas.ingestion import NormalizedFacilityLocation, missing_field_updates


def test_location_canonical_key_is_the_facility_natural_key() -> None:
    location = NormalizedFacilityLocation(
        facility_name="Synthetic Hospital", city="Boston", state="MA", country="United States"
    )

    assert location.canonical_key == facility_canonical_key(
        "Synthetic Hospital", "Boston", "MA", "United States"
    )


def test_missing_field_updates_fills_only_fields_the_current_record_lacks() -> None:
    current = NormalizedFacilityLocation(
        facility_name="H", zip_code="02115", local_contact_name=None
    )
    incoming = NormalizedFacilityLocation(
        facility_name="H", zip_code="99999", local_contact_name="Dr. Synthetic", country=None
    )

    updates = missing_field_updates(
        current, incoming, ("zip_code", "local_contact_name", "country")
    )

    # zip_code is kept (never overwritten); country stays missing (incoming has none either).
    assert updates == {"local_contact_name": "Dr. Synthetic"}
