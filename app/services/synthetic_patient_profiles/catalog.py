"""Clinical content for synthetic profiles: scenario templates, comorbidities, labs, locations.

All values are plausible reference data, never real patient records. Locations are ZIP-centroid
coordinates near US cancer centers, never street addresses.
"""

from app.services.synthetic_patient_profiles.scenario import Scenario

ICD10 = "http://hl7.org/fhir/sid/icd-10-cm"
# Picks a scenario per patient instead of using one for the whole batch.
MIXED = "mixed"

_NEG = "NEGATIVE"
_POS = "POSITIVE"

SCENARIOS: dict[str, Scenario] = {
    "nsclc": Scenario(
        subtypes=(
            (
                "Non-small cell lung cancer, adenocarcinoma, EGFR-mutant, stage IV",
                "C34.90",
                {"EGFR": _POS, "ALK": _NEG},
                (("osimertinib",),),
            ),
            (
                "Non-small cell lung cancer, adenocarcinoma, ALK-rearranged, stage IV",
                "C34.90",
                {"EGFR": _NEG, "ALK": _POS},
                (("alectinib",),),
            ),
            (
                "Non-small cell lung cancer, adenocarcinoma, stage IV",
                "C34.90",
                {"EGFR": _NEG, "ALK": _NEG},
                (("carboplatin", "pemetrexed", "pembrolizumab"), ("pembrolizumab",)),
            ),
            (
                "Non-small cell lung cancer, squamous, stage IIIB",
                "C34.91",
                {"EGFR": _NEG, "ALK": _NEG},
                (("carboplatin", "paclitaxel", "pembrolizumab"), ("durvalumab",)),
            ),
        ),
        sexes=("MALE", "FEMALE"),
        age_range=(40, 85),
        biomarkers=(
            ("EGFR", (_POS, _NEG)),
            ("ALK", (_POS, _NEG)),
            ("PD-L1", ("HIGH", "LOW", _NEG)),
        ),
        extra_labs=(),
        key_workup="PD-L1",
    ),
    "breast": Scenario(
        subtypes=(
            (
                "Malignant neoplasm of breast, HER2-positive, metastatic",
                "C50.912",
                {"HER2": _POS},
                (("trastuzumab", "pertuzumab", "docetaxel"), ("trastuzumab deruxtecan",)),
            ),
            (
                "Malignant neoplasm of breast, triple-negative, stage II",
                "C50.911",
                {"HER2": _NEG, "ER": _NEG, "PR": _NEG},
                (("pembrolizumab", "carboplatin", "paclitaxel"),),
            ),
            (
                "Malignant neoplasm of breast, hormone receptor-positive, stage IIIA",
                "C50.919",
                {"HER2": _NEG, "ER": _POS},
                (("letrozole", "palbociclib"), ("anastrozole",)),
            ),
        ),
        sexes=("FEMALE",),
        age_range=(28, 80),
        biomarkers=(("HER2", (_POS, _NEG)), ("ER", (_POS, _NEG)), ("PR", (_POS, _NEG))),
        extra_labs=(("Left ventricular ejection fraction (ECHO)", "10230-1", 50, 70, "%"),),
        key_workup="Left ventricular ejection fraction (ECHO)",
    ),
    "prostate": Scenario(
        subtypes=(
            (
                "Malignant neoplasm of prostate, metastatic castration-resistant",
                "C61",
                {},
                (("enzalutamide", "leuprolide"), ("docetaxel", "leuprolide")),
            ),
            (
                "Malignant neoplasm of prostate, metastatic hormone-sensitive",
                "C61",
                {},
                (("abiraterone", "prednisone", "leuprolide"),),
            ),
        ),
        sexes=("MALE",),
        age_range=(50, 88),
        biomarkers=(("BRCA2", (_POS, _NEG, _NEG)), ("AR-V7", (_POS, _NEG))),
        extra_labs=(("Prostate specific antigen", "2857-1", 0.5, 80, "ng/mL"),),
        key_workup="Prostate specific antigen",
    ),
    "colorectal": Scenario(
        subtypes=(
            (
                "Malignant neoplasm of colon, metastatic, MSI-high",
                "C18.9",
                {"MSI": "MSI-H"},
                (("pembrolizumab",),),
            ),
            (
                "Malignant neoplasm of colon, metastatic, KRAS-mutant",
                "C18.9",
                {"MSI": "MSS", "KRAS": "MUTANT"},
                (("FOLFOX", "bevacizumab"),),
            ),
            (
                "Malignant neoplasm of rectum, stage III, KRAS wild-type",
                "C20",
                {"MSI": "MSS", "KRAS": "WILD_TYPE"},
                (("FOLFIRI", "cetuximab"), ("FOLFOX",)),
            ),
        ),
        sexes=("MALE", "FEMALE"),
        age_range=(35, 85),
        biomarkers=(
            ("KRAS", ("MUTANT", "WILD_TYPE")),
            ("MSI", ("MSI-H", "MSS")),
            ("BRAF V600E", (_POS, _NEG, _NEG)),
        ),
        extra_labs=(("Carcinoembryonic antigen", "2039-6", 1, 120, "ng/mL"),),
        key_workup="MSI",
    ),
    "ovarian": Scenario(
        subtypes=(
            (
                "Malignant neoplasm of ovary, high-grade serous, BRCA1-mutant",
                "C56.9",
                {"BRCA1": _POS, "HRD": _POS},
                (("olaparib",), ("carboplatin", "paclitaxel")),
            ),
            (
                "Malignant neoplasm of ovary, high-grade serous",
                "C56.9",
                {"BRCA1": _NEG},
                (("carboplatin", "paclitaxel", "bevacizumab"), ("niraparib",)),
            ),
            (
                "Malignant neoplasm of ovary, clear cell",
                "C56.9",
                {"BRCA1": _NEG, "HRD": _NEG},
                (("carboplatin", "paclitaxel"),),
            ),
        ),
        sexes=("FEMALE",),
        age_range=(35, 85),
        biomarkers=(("BRCA1", (_POS, _NEG)), ("HRD", (_POS, _NEG))),
        extra_labs=(("CA-125", "10334-1", 10, 900, "U/mL"),),
        key_workup="CA-125",
    ),
    "aml": Scenario(
        subtypes=(
            (
                "Acute myeloid leukemia, FLT3-ITD-positive, not in remission",
                "C92.00",
                {"FLT3-ITD": _POS},
                (("cytarabine", "daunorubicin", "midostaurin"), ("gilteritinib",)),
            ),
            (
                "Acute myeloid leukemia, not in remission",
                "C92.00",
                {"FLT3-ITD": _NEG},
                (("cytarabine", "daunorubicin"), ("venetoclax", "azacitidine")),
            ),
        ),
        sexes=("MALE", "FEMALE"),
        age_range=(20, 85),
        biomarkers=(
            ("FLT3-ITD", (_POS, _NEG)),
            ("NPM1", ("MUTATED", "WILD_TYPE")),
            ("IDH1", ("MUTATED", "WILD_TYPE", "WILD_TYPE")),
        ),
        extra_labs=(),
        key_workup="FLT3-ITD",
        cytopenic=True,
    ),
}

# Common trial exclusions: (display, ICD-10-CM, medication or None, lab overrides).
COMORBIDITIES: tuple[tuple[str, str, str | None, dict[str, tuple[float, float]]], ...] = (
    (
        "Chronic kidney disease, stage 4",
        "N18.4",
        None,
        {"eGFR": (15, 29), "Creatinine": (2.2, 3.5)},
    ),
    ("Chronic viral hepatitis B", "B18.1", "entecavir", {"ALT": (60, 140), "AST": (60, 150)}),
    ("Systemic lupus erythematosus", "M32.9", "hydroxychloroquine", {}),
    ("HIV disease, on antiretroviral therapy", "B20", "bictegravir/emtricitabine/tenofovir", {}),
    (
        "Heart failure with reduced ejection fraction",
        "I50.20",
        "sacubitril/valsartan",
        {"Left ventricular ejection fraction (ECHO)": (25, 40)},
    ),
    ("Type 2 diabetes mellitus", "E11.9", "metformin", {}),
)

# (name, LOINC, normal low, normal high, unit), measured for every patient.
CORE_LABS: tuple[tuple[str, str, float, float, str], ...] = (
    ("Hemoglobin", "718-7", 11.5, 15.5, "g/dL"),
    ("Absolute neutrophil count", "751-8", 2.0, 6.5, "10*3/uL"),
    ("Platelets", "777-3", 160, 380, "10*3/uL"),
    ("Creatinine", "2160-0", 0.6, 1.2, "mg/dL"),
    ("eGFR", "33914-3", 65, 115, "mL/min/1.73m2"),
    ("ALT", "1742-6", 12, 40, "U/L"),
    ("AST", "1920-8", 14, 40, "U/L"),
    ("Total bilirubin", "1975-2", 0.3, 1.1, "mg/dL"),
)

# Hematologic malignancy: marrow failure lowers these counts (Scenario.cytopenic).
CYTOPENIC_BOUNDS: dict[str, tuple[float, float]] = {
    "Hemoglobin": (7.5, 9.5),
    "Absolute neutrophil count": (0.3, 1.0),
    "Platelets": (20, 80),
}

# ZIP-centroid coordinates near US cancer centers: realistic for site ranking, never an address.
LOCATIONS: tuple[tuple[str, str, str, float, float], ...] = (
    ("Boston", "MA", "02115", 42.3376, -71.1046),
    ("New York", "NY", "10065", 40.7644, -73.9566),
    ("Philadelphia", "PA", "19104", 39.9496, -75.1932),
    ("Pittsburgh", "PA", "15232", 40.4573, -79.9479),
    ("Baltimore", "MD", "21287", 39.2972, -76.5927),
    ("Durham", "NC", "27710", 36.0076, -78.9378),
    ("Atlanta", "GA", "30322", 33.7925, -84.3239),
    ("Miami", "FL", "33136", 25.7896, -80.2111),
    ("Birmingham", "AL", "35233", 33.5066, -86.8022),
    ("Nashville", "TN", "37232", 36.1425, -86.8007),
    ("Cleveland", "OH", "44195", 41.5025, -81.6213),
    ("Chicago", "IL", "60611", 41.8955, -87.6211),
    ("St. Louis", "MO", "63110", 38.6352, -90.2643),
    ("Minneapolis", "MN", "55455", 44.9740, -93.2277),
    ("Omaha", "NE", "68198", 41.2556, -95.9790),
    ("Dallas", "TX", "75390", 32.8128, -96.8399),
    ("Houston", "TX", "77030", 29.7079, -95.3977),
    ("Albuquerque", "NM", "87131", 35.0857, -106.6206),
    ("Aurora", "CO", "80045", 39.7453, -104.8382),
    ("Salt Lake City", "UT", "84112", 40.7660, -111.8400),
    ("Billings", "MT", "59101", 45.7833, -108.5007),
    ("Phoenix", "AZ", "85054", 33.6597, -111.9581),
    ("Los Angeles", "CA", "90095", 34.0663, -118.4455),
    ("Portland", "OR", "97239", 45.4993, -122.6858),
    ("Seattle", "WA", "98109", 47.6275, -122.3310),
)

# ECOG 0 (fully active) .. 4 (bedbound); weighted toward the ambulatory trial population.
ECOG_WEIGHTS: tuple[int, ...] = (30, 40, 18, 9, 3)
