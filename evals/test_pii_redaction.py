"""The PII redaction rule (US-5.1): which identifiers are replaced, and what must survive."""

import json

import pytest

from app.core.pii_redaction import (
    EMAIL_PLACEHOLDER,
    MRN_PLACEHOLDER,
    PHONE_PLACEHOLDER,
    SSN_PLACEHOLDER,
    PiiRedaction,
    redact_pii,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SSN 123-45-6789.", f"SSN {SSN_PLACEHOLDER}."),
        ("SSN 123 45 6789.", f"SSN {SSN_PLACEHOLDER}."),
        ("call (555) 123-4567", f"call {PHONE_PLACEHOLDER}"),
        ("call 555-123-4567", f"call {PHONE_PLACEHOLDER}"),
        ("call 555.123.4567", f"call {PHONE_PLACEHOLDER}"),
        ("call +1 555 123 4567", f"call {PHONE_PLACEHOLDER}"),
        ("to jane.doe@example.org now", f"to {EMAIL_PLACEHOLDER} now"),
        ("to j_d+tag@mail.example.co.uk", f"to {EMAIL_PLACEHOLDER}"),
        # For an MRN only the number or code is the identifier: the label stays.
        ("MRN: 778899", f"MRN: {MRN_PLACEHOLDER}"),
        ("mrn-00123", f"mrn-{MRN_PLACEHOLDER}"),
        ("MRN 778899", f"MRN {MRN_PLACEHOLDER}"),
        ("Medical record number # A55120", f"Medical record number # {MRN_PLACEHOLDER}"),
        ("MEDICAL RECORD NUMBER:Z-7781", f"MEDICAL RECORD NUMBER:{MRN_PLACEHOLDER}"),
    ],
)
def test_each_recognised_form_is_replaced_by_its_placeholder(text: str, expected: str) -> None:
    assert redact_pii([text]).texts == (expected,)


@pytest.mark.parametrize(
    "text",
    [
        "eGFR 68.5 mL/min",
        "ECOG 1",
        "ANC >= 1500/uL",
        "LVEF >= 50%",
        "2026-01-15",
        "2026-01-15T09:30:00Z",
        "NCT09990001",
        "I3",
        "SYNTH-PT-001",
        # Bare digit runs are deferred: they cannot be told from registry or lab numbers.
        "registry 123456789",
        "lab ref 5551234567",
        # "MR" means mitral regurgitation; an MRN label with no number is not an identifier.
        "MR# 3, moderate",
        "MRN pending",
        "Hemoglobin 13.1 g/dL",
    ],
)
def test_clinical_values_pass_through_unchanged(text: str) -> None:
    result = redact_pii([text])

    assert result.texts == (text,)
    assert not result.found


def test_score_beside_a_phone_number_keeps_its_value() -> None:
    # "+1" is the only country code recognised, so a bare "1" before a number is never eaten.
    assert redact_pii(["ECOG 1 555-123-4567"]).texts == (f"ECOG 1 {PHONE_PLACEHOLDER}",)


def test_counts_are_per_kind_and_summed_over_every_text() -> None:
    result = redact_pii(
        [
            "SSN 123-45-6789 and 987-65-4321; call (555) 123-4567",
            "jane.doe@example.org, MRN: 778899",
            "nothing here",
        ]
    )

    assert result == PiiRedaction(
        texts=(
            f"SSN {SSN_PLACEHOLDER} and {SSN_PLACEHOLDER}; call {PHONE_PLACEHOLDER}",
            f"{EMAIL_PLACEHOLDER}, MRN: {MRN_PLACEHOLDER}",
            "nothing here",
        ),
        ssn=2,
        phone=1,
        email=1,
        mrn=1,
    )
    assert result.found


def test_serialized_json_stays_valid_and_keeps_its_clinical_values() -> None:
    # The gateway scrubs the request text the provider receives, so JSON must survive it.
    payload = {
        "patient": {
            "patient_id": "SYNTH-PT-001",
            "conditions": ["Breast cancer; SSN 123-45-6789; MRN: 778899"],
            "lab_results": [{"name": "eGFR", "value": 68.5, "unit": "mL/min"}],
            "onset": "2026-01-15",
        }
    }

    (scrubbed,) = redact_pii([json.dumps(payload)]).texts

    assert json.loads(scrubbed)["patient"] == payload["patient"] | {
        "conditions": [f"Breast cancer; SSN {SSN_PLACEHOLDER}; MRN: {MRN_PLACEHOLDER}"]
    }


def test_no_texts_means_nothing_found() -> None:
    assert redact_pii([]) == PiiRedaction(texts=())
