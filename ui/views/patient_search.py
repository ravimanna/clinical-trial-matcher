"""How a patient search response reads on the workbench (US-5.2a): pure, no Streamlit.

Safety wording lives here so it is tested once. An unevaluated trial is "not yet evaluated",
never ineligible or a non-match (AC3). The word "ineligible" is kept for its count's label
alone. Rows keep the API's order and never carry the model's confidence (AC4). A result reads
as accepted only once a clinician accepted it (AC5). Distances are straight-line miles, and
unmeasured sites are flagged, not dropped (AC6). The patient's own location is never shown
(AC10).
"""

from collections.abc import Mapping
from typing import Any

SITES_COLUMN = "Nearest recruiting sites (straight-line miles)"
COLUMNS = ("NCT ID", "Title", "Verdict", "Missing workup", SITES_COLUMN, "Review status")

_VERDICTS = {
    "ELIGIBLE": "Eligible",
    "POTENTIALLY_ELIGIBLE": "Potentially eligible",
    # Never listed by the search; worded so that "ineligible" stays the count's label only.
    "INELIGIBLE": "Not eligible",
}
_REVIEW_STATUSES = {
    "PENDING_REVIEW": "Pending clinician review",
    "ACCEPTED": "Accepted by clinician",
    "REJECTED": "Rejected by clinician",
}
_NO_SITE_TEXT = {
    "NONE_WITHIN_RADIUS": "None within {radius:g} mi",
    "PATIENT_LOCATION_UNKNOWN": "Patient location unknown",
}

Search = Mapping[str, Any]
Result = Mapping[str, Any]


def verdict_label(status: str) -> str:
    return _VERDICTS.get(status, status.replace("_", " ").capitalize())


def review_status_label(status: str) -> str:
    # Unknown means not known to be reviewed: it must never read as accepted.
    return _REVIEW_STATUSES.get(status, "Review status unknown")


def sites_cell(result: Result, radius_miles: float | None = None) -> str:
    parts = [
        f"{site['facility_name']} ({site['distance_miles']:.1f} mi)"
        for site in result["nearest_sites"]
        if site.get("distance_miles") is not None
    ]
    unmeasured = result["sites_distance_unknown_count"]
    if unmeasured:
        parts.append(f"{unmeasured} site{'s' if unmeasured != 1 else ''}: distance unknown")
    if parts:
        return "; ".join(parts)
    template = _NO_SITE_TEXT.get(result["nearest_site_status"], "No recruiting site listed")
    return template.format(radius=radius_miles)


def result_rows(search: Search) -> list[dict[str, str]]:
    """One row per listed result, in the order the API returned them."""
    return [
        dict(
            zip(
                COLUMNS,
                (
                    result["nct_id"],
                    result["study_brief_title"],
                    verdict_label(result["overall_status"]),
                    "; ".join(result["missing_information_flags"]) or "None",
                    sites_cell(result, search.get("radius_miles")),
                    review_status_label(result["review_status"]),
                ),
                strict=True,
            )
        )
        for result in search["results"]
    ]


def count_metrics(search: Search) -> list[tuple[str, int]]:
    # "Evaluated" is the evaluations this search stored, as the API counts them; reused results
    # are listed but not counted again, and failed trials count under "Failed" only.
    return [
        ("Passed hard rules", search["candidate_total"]),
        ("Evaluated", search["evaluated_count"]),
        ("Not yet evaluated", search["not_evaluated_count"]),
        ("Ineligible (not listed)", search["ineligible_count"]),
        ("Failed", len(search["failed"])),
    ]


def failed_trial_messages(search: Search) -> list[str]:
    return [f"{failed['nct_id']}: evaluation failed" for failed in search["failed"]]


def not_evaluated_message(search: Search) -> str | None:
    count = search["not_evaluated_count"]
    if not count:
        return None
    trials = "trial" if count == 1 else "trials"
    return f"{count} {trials} not yet evaluated. Search again to evaluate the next ones."


def patient_location_unknown(search: Search) -> bool:
    return any(
        result["nearest_site_status"] == "PATIENT_LOCATION_UNKNOWN" for result in search["results"]
    )
