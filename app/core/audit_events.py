"""Audit-ledger entity types and actions, shared by every service that writes or references them.

Kept in one place because a match references the `STUDY_INGESTED` / `PATIENT_SEEDED` entries of
its inputs: the writer and the reader must agree on the names, and neither service should import
the other to learn them.
"""

AUDIT_ENTITY_STUDY = "Study"
AUDIT_ACTION_STUDY_INGESTED = "STUDY_INGESTED"

AUDIT_ENTITY_SYNTHETIC_PATIENT = "synthetic_patient"
AUDIT_ACTION_PATIENT_SEEDED = "PATIENT_SEEDED"

AUDIT_ENTITY_TRIAL_MATCH = "trial_match"
AUDIT_ACTION_MATCH_EVALUATED = "MATCH_EVALUATED"
AUDIT_ACTION_MATCH_REVIEWED = "MATCH_REVIEWED"

AUDIT_ENTITY_COHORT_SCREENING = "cohort_screening"
AUDIT_ACTION_COHORT_SCREENING = "COHORT_SCREENING"

AUDIT_ENTITY_PATIENT_SEARCH = "patient_search"
AUDIT_ACTION_PATIENT_SEARCH = "PATIENT_SEARCH"
