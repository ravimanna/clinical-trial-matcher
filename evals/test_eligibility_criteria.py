"""split_eligibility_criteria: numbering a trial's criteria into top-level bullets (pure).

Inputs are synthetic but copy the formats seen in live ClinicalTrials.gov data: `* ` bullets with
markdown-escaped `1\\)` numbering, `1.` lists with indented sub-points, and multi-section text.
"""

import pytest

from app.domain.eligibility_criteria import split_eligibility_criteria
from app.schemas.eligibility import ClauseType


def _ids_and_texts(raw: str) -> list[tuple[str, str]]:
    return [(item.criterion_id, item.text) for item in split_eligibility_criteria(raw)]


def test_star_bullets_with_escaped_numbering_are_numbered_per_section() -> None:
    raw = (
        "Inclusion Criteria:\n\n"
        "* 1\\) HER2 positive breast cancer confirmed by biopsy;\n"
        "* 2\\) Clinical stage T1-T4, N0-N3, M0;\n\n"
        "Exclusion Criteria:\n\n"
        "* 1\\) Metastatic or bilateral breast cancer;\n"
    )

    assert _ids_and_texts(raw) == [
        ("I1", "HER2 positive breast cancer confirmed by biopsy;"),
        ("I2", "Clinical stage T1-T4, N0-N3, M0;"),
        ("E1", "Metastatic or bilateral breast cancer;"),
    ]


def test_indented_sub_points_stay_with_their_parent_bullet() -> None:
    raw = (
        "Inclusion Criteria:\n\n"
        "1. Platinum-resistant ovarian cancer, defined as:\n"
        "   1. Objective radiographic progression; OR\n"
        "   2. Persistent CA125 elevation\n\n"
        "      * after at least 3 prior lines\n"
        "2. ECOG 0-1\n"
        "Exclusion Criteria:\n"
        "1. Active CNS metastases\n"
    )

    assert _ids_and_texts(raw) == [
        (
            "I1",
            "Platinum-resistant ovarian cancer, defined as: Objective radiographic progression; "
            "OR Persistent CA125 elevation after at least 3 prior lines",
        ),
        ("I2", "ECOG 0-1"),
        ("E1", "Active CNS metastases"),
    ]


def test_continuation_lines_and_markdown_escapes_are_folded_in() -> None:
    raw = "Inclusion Criteria:\n- Recurrence \\<6 months after platinum\nwithin the trial window\n"

    assert _ids_and_texts(raw) == [
        ("I1", "Recurrence <6 months after platinum within the trial window")
    ]


def test_repeated_sections_continue_numbering_and_header_variants_are_recognised() -> None:
    raw = (
        "**Key Inclusion Criteria:**\n* Adult\n"
        "Inclusion criteria for Part B:\n* HER2-low\n"
        "# EXCLUSION CRITERIA\n* Pregnancy\n"
    )

    items = split_eligibility_criteria(raw)

    assert [(i.criterion_id, i.clause_type) for i in items] == [
        ("I1", ClauseType.INCLUSION),
        ("I2", ClauseType.INCLUSION),
        ("E1", ClauseType.EXCLUSION),
    ]


def test_preamble_and_section_lead_in_text_are_not_criteria() -> None:
    raw = (
        "Patients must meet all of the following.\n"
        "Inclusion Criteria:\n"
        "Participants must:\n"
        "* Be 18 or older\n"
    )

    assert _ids_and_texts(raw) == [("I1", "Be 18 or older")]


@pytest.mark.parametrize("placeholder", ["None", "none.", "N/A", "NA", "Not applicable", "Nil"])
def test_a_placeholder_bullet_is_not_a_criterion(placeholder: str) -> None:
    raw = (
        "Inclusion Criteria:\n\n* Stage I-IV HER2-positive breast cancer\n\n"
        f"Exclusion Criteria:\n\n* {placeholder}"
    )

    # The section is empty, not unsplittable: the inclusion criteria are still numbered.
    assert _ids_and_texts(raw) == [("I1", "Stage I-IV HER2-positive breast cancer")]


def test_a_criterion_that_starts_with_none_is_kept() -> None:
    raw = (
        "Inclusion Criteria:\n\n* Adults\n\n"
        "Exclusion Criteria:\n\n* None of the following: active CNS metastases\n* N/A"
    )

    assert _ids_and_texts(raw) == [
        ("I1", "Adults"),
        ("E1", "None of the following: active CNS metastases"),
    ]


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "   ",
        "* Adult\n* ECOG 0-1\n",  # bullets, but no section headers
        "Inclusion Criteria:\n* Adult\nExclusion Criteria:\nNo prior chemotherapy.\n",
    ],
    ids=["none", "blank", "no-headers", "paragraph-section"],
)
def test_text_that_cannot_be_split_reliably_yields_nothing(raw: str | None) -> None:
    # A partial split would let the unsplit section go unchecked unnoticed.
    assert split_eligibility_criteria(raw) == []
