"""Point-of-care workbench: patient search (US-5.2a). Run with `streamlit run ui/workbench.py`.

Pick a registry patient, run a trial search as a fixed demo user, and read the ranked results.
Everything comes from the matching service's HTTP API at `API_BASE_URL`; the wording and the
in-flight rule live in the modules imported below, where they are unit-tested.
"""

import pandas as pd
import streamlit as st

from api import matching_api
from api.matching_api_errors import MatchingApiError
from demo_user import DEMO_USERS, DemoUser
from pending_search import (
    PendingSearch,
    finish_search,
    request_search,
    search_running,
    started_search,
)
from views.patient_search import (
    COLUMNS,
    count_metrics,
    failed_trial_messages,
    not_evaluated_message,
    patient_location_unknown,
    result_rows,
)

NOTICE = "Synthetic data only, not for clinical use. Demo identities are not authenticated."
RESULT_KEY = "search_result"
ERROR_KEY = "search_error"


def _clear_result() -> None:
    """A changed choice makes the shown result someone else's search: drop it."""
    st.session_state[RESULT_KEY] = None
    st.session_state[ERROR_KEY] = None


def _request_search() -> None:
    state = st.session_state
    search = PendingSearch(
        actor=state["actor"],
        patient_id=state["patient"],
        max_trials=int(state["max_trials"]),
        radius_miles=float(state["radius_miles"]),
    )
    if request_search(state, search):
        _clear_result()


st.set_page_config(page_title="Workbench: patient search", page_icon=":material/search:")
st.title("Patient search")
st.info(NOTICE, icon=":material/info:")

client = matching_api.connect(matching_api.api_base_url())
patient_ids: list[str] = []
try:
    patient_ids = client.list_patient_ids()
except MatchingApiError as exc:
    st.error(exc.user_message, icon=":material/error:")
else:
    if not patient_ids:
        st.info("No patients in the registry.", icon=":material/person_off:")

running = search_running(st.session_state)
with st.container(horizontal=True, vertical_alignment="bottom"):
    st.selectbox(
        "Acting as (demo user)",
        DEMO_USERS,
        format_func=lambda user: user.display_name,
        key="actor",
        on_change=_clear_result,
        disabled=running,
    )
    if patient_ids:
        st.selectbox(
            "Patient", patient_ids, key="patient", on_change=_clear_result, disabled=running
        )
    st.number_input(
        "Trials to evaluate",
        min_value=1,
        max_value=matching_api.SEARCH_MAX_TRIALS,
        value=matching_api.SEARCH_DEFAULT_MAX_TRIALS,
        step=1,
        key="max_trials",
        on_change=_clear_result,
        disabled=running,
    )
    st.number_input(
        "Radius (straight-line miles)",
        min_value=1.0,
        max_value=matching_api.SEARCH_MAX_RADIUS_MILES,
        value=matching_api.SEARCH_DEFAULT_RADIUS_MILES,
        step=10.0,
        key="radius_miles",
        on_change=_clear_result,
        disabled=running,
    )
    st.button(
        "Search trials",
        key="search",
        type="primary",
        icon=":material/search:",
        on_click=_request_search,
        disabled=running or not patient_ids,
    )

pending = started_search(st.session_state)
if pending is not None:
    try:
        with st.spinner(
            f"Searching trials for {pending.patient_id}. "
            "A search of many trials can take several minutes."
        ):
            st.session_state[RESULT_KEY] = client.search_patient_trials(
                pending.actor,
                patient_id=pending.patient_id,
                max_trials=pending.max_trials,
                radius_miles=pending.radius_miles,
            )
    except MatchingApiError as exc:
        st.session_state[ERROR_KEY] = exc.user_message
    finally:
        finish_search(st.session_state)
    st.rerun()

error: str | None = st.session_state.get(ERROR_KEY)
if error:
    st.error(error, icon=":material/error:")

search = st.session_state.get(RESULT_KEY)
if search:
    actor: DemoUser = st.session_state["actor"]
    st.subheader(f"Results for {search['patient_id']}")
    st.caption(f"Searched as {actor.display_name}. Distances are straight-line miles.")
    with st.container(horizontal=True):
        for label, value in count_metrics(search):
            st.metric(label, value, border=True)
    if patient_location_unknown(search):
        st.warning(
            "Patient location unknown: site distances cannot be measured. "
            "Every result is still shown.",
            icon=":material/location_off:",
        )
    if not search["ranking_applied"]:
        st.caption(
            "Relevance ranking was unavailable for this search, so trials were taken in the "
            "order they were last updated."
        )
    rows = result_rows(search)
    if rows:
        st.table(
            pd.DataFrame(rows, columns=list(COLUMNS)),
            hide_index=True,
            alt="Trial results for the patient, in the order the search returned them",
        )
    else:
        st.info("No eligible or potentially eligible results to list.")
    for message in failed_trial_messages(search):
        st.warning(message, icon=":material/report:")
    note = not_evaluated_message(search)
    if note:
        st.info(note, icon=":material/pending:")
