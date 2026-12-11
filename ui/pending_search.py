"""The one search a page session may have in flight (US-5.2a AC9).

The search button's callback requests a search, and the page script runs it and then finishes
it. While one is running the button is disabled, and a second press starts nothing.
"""

from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Any

from demo_user import DemoUser

PENDING_SEARCH_KEY = "pending_search"

# The shape of `st.session_state`, whose keys may be str or int.
SessionState = MutableMapping[str | int, Any]


@dataclass(frozen=True)
class PendingSearch:
    actor: DemoUser
    patient_id: str
    max_trials: int
    radius_miles: float


def request_search(state: SessionState, search: PendingSearch) -> bool:
    """Start `search` unless one is already running; return whether it was started."""
    if search_running(state):
        return False
    state[PENDING_SEARCH_KEY] = search
    return True


def search_running(state: SessionState) -> bool:
    return state.get(PENDING_SEARCH_KEY) is not None


def started_search(state: SessionState) -> PendingSearch | None:
    return state.get(PENDING_SEARCH_KEY)


def finish_search(state: SessionState) -> None:
    state.pop(PENDING_SEARCH_KEY, None)
