"""Template describing one cancer type for synthetic profile building."""

from dataclasses import dataclass

# A clinical subtype: (condition display, ICD-10-CM code, biomarker results the subtype defines,
# regimens consistent with it). Pinned results override random draws, so a "triple-negative"
# chart is never HER2-positive and osimertinib is only given to EGFR-mutant lung cancer.
Subtype = tuple[str, str, dict[str, str], tuple[tuple[str, ...], ...]]


@dataclass(frozen=True)
class Scenario:
    subtypes: tuple[Subtype, ...]
    sexes: tuple[str, ...]
    age_range: tuple[int, int]
    # (name, possible results) drawn independently unless the subtype pins them.
    biomarkers: tuple[tuple[str, tuple[str, ...]], ...]
    # (name, LOINC, low, high, unit) measured only for this scenario.
    extra_labs: tuple[tuple[str, str, float, float, str], ...]
    # Biomarker or lab name that trials commonly require at pre-screen; may be withheld.
    key_workup: str
    cytopenic: bool = False  # hematologic malignancy: marrow failure lowers blood counts
