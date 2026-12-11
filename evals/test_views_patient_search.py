"""Unit tests for ui/views/patient_search.py: how a patient search response reads on screen."""

from typing import Any

import pytest

from views.patient_search import (
    COLUMNS,
    count_metrics,
    failed_trial_messages,
    not_evaluated_message,
    patient_location_unknown,
    result_rows,
    review_status_label,
    sites_cell,
    verdict_label,
)


def _site(name: str, distance: float | None) -> dict[str, Any]:
    return {
        "facility_name": name,
        "city": "Brookline",
        "state": "MA",
        "zip_code": "02445",
        "distance_miles": distance,
    }


def _result(nct_id: str = "NCT09995201", **changes: Any) -> dict[str, Any]:
    return {
        "nct_id": nct_id,
        "study_brief_title": f"Synthetic Study {nct_id}",
        "overall_status": "ELIGIBLE",
        "missing_information_flags": [],
        "review_status": "PENDING_REVIEW",
        "model_reported_confidence": 0.83,  # never shown, even if the API ever sent it
        "nearest_sites": [_site("Synthetic Brookline Site", 1.04)],
        "nearest_site_status": "WITHIN_RADIUS",
        "sites_distance_unknown_count": 0,
    } | changes


def _search(**changes: Any) -> dict[str, Any]:
    return {
        "radius_miles": 100.0,
        "candidate_total": 4,
        "reused_count": 1,
        "evaluated_count": 2,
        "not_evaluated_count": 1,
        "ineligible_count": 1,
        "failed": [{"nct_id": "NCT09995203", "error_code": "OPENAI_REJECTED"}],
        "results": [_result()],
    } | changes


# --- Verdicts and review status --------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "label"),
    [("ELIGIBLE", "Eligible"), ("POTENTIALLY_ELIGIBLE", "Potentially eligible")],
)
def test_verdicts_read_in_plain_words(status: str, label: str) -> None:
    assert verdict_label(status) == label


def test_an_ineligible_verdict_never_reads_as_ineligible() -> None:
    # The search lists no ineligible results; if one ever arrived, the page still keeps the word
    # for the count's label only (AC3).
    assert "ineligible" not in verdict_label("INELIGIBLE").lower()


@pytest.mark.parametrize(
    ("status", "label"),
    [
        ("PENDING_REVIEW", "Pending clinician review"),
        ("ACCEPTED", "Accepted by clinician"),
        ("REJECTED", "Rejected by clinician"),
    ],
)
def test_review_status_reads_as_the_clinicians_decision(status: str, label: str) -> None:
    assert review_status_label(status) == label


def test_an_unknown_review_status_is_never_presented_as_accepted() -> None:
    label = review_status_label("SOMETHING_NEW")
    assert "accepted" not in label.lower() and "approved" not in label.lower()


# --- Sites -----------------------------------------------------------------------------------


def test_sites_cell_names_each_site_with_its_straight_line_distance() -> None:
    cell = sites_cell(_result(nearest_sites=[_site("Near Site", 1.04), _site("Far Site", 35.96)]))
    assert cell == "Near Site (1.0 mi); Far Site (36.0 mi)"


def test_sites_cell_flags_sites_whose_distance_is_unknown() -> None:
    assert sites_cell(_result(sites_distance_unknown_count=1)).endswith(
        "; 1 site: distance unknown"
    )
    assert sites_cell(_result(nearest_sites=[], sites_distance_unknown_count=2)) == (
        "2 sites: distance unknown"
    )


def test_sites_cell_says_when_no_site_is_within_the_radius() -> None:
    cell = sites_cell(_result(nearest_sites=[], nearest_site_status="NONE_WITHIN_RADIUS"), 25.0)
    assert cell == "None within 25 mi"


def test_sites_cell_says_when_the_patients_location_is_unknown() -> None:
    cell = sites_cell(_result(nearest_sites=[], nearest_site_status="PATIENT_LOCATION_UNKNOWN"))
    assert cell == "Patient location unknown"


def test_sites_cell_never_shows_a_zip_code() -> None:
    assert "02445" not in sites_cell(_result())


# --- Rows and counts -------------------------------------------------------------------------


def test_rows_keep_the_api_order_in_the_contract_columns() -> None:
    first = _result("NCT09995204")
    second = _result(
        "NCT09995201",
        overall_status="POTENTIALLY_ELIGIBLE",
        missing_information_flags=["LVEF_MISSING", "ECOG_MISSING"],
        review_status="ACCEPTED",
    )

    rows = result_rows(_search(results=[first, second]))

    assert [list(row) for row in rows] == [list(COLUMNS)] * 2
    assert [row["NCT ID"] for row in rows] == ["NCT09995204", "NCT09995201"]
    assert rows[1] == {
        "NCT ID": "NCT09995201",
        "Title": "Synthetic Study NCT09995201",
        "Verdict": "Potentially eligible",
        "Missing workup": "LVEF_MISSING; ECOG_MISSING",
        "Nearest recruiting sites (straight-line miles)": "Synthetic Brookline Site (1.0 mi)",
        "Review status": "Accepted by clinician",
    }
    assert rows[0]["Missing workup"] == "None"


def test_rows_never_carry_the_model_confidence() -> None:
    (row,) = result_rows(_search())
    assert "0.83" not in " ".join(row.values())
    assert not any("confidence" in column.lower() for column in row)


def test_counts_follow_the_api_with_evaluated_as_new_evaluations_only() -> None:
    assert count_metrics(_search()) == [
        ("Passed hard rules", 4),
        ("Evaluated", 2),
        ("Not yet evaluated", 1),
        ("Ineligible (not listed)", 1),
        ("Failed", 1),
    ]


def test_failed_trials_are_named_and_marked() -> None:
    assert failed_trial_messages(_search()) == ["NCT09995203: evaluation failed"]


def test_not_evaluated_trials_are_described_as_not_yet_evaluated() -> None:
    message = not_evaluated_message(_search(not_evaluated_count=3))
    assert message is not None
    assert "3 trials not yet evaluated" in message
    assert "ineligible" not in message.lower() and "no match" not in message.lower()
    assert not_evaluated_message(_search(not_evaluated_count=0)) is None


def test_patient_location_is_unknown_only_when_a_result_says_so() -> None:
    unknown = _result(nearest_sites=[], nearest_site_status="PATIENT_LOCATION_UNKNOWN")
    assert patient_location_unknown(_search(results=[unknown]))
    assert not patient_location_unknown(_search())
