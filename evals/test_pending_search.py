"""Unit tests for ui/pending_search.py: one search at a time per page session (AC9).

An `AppTest` run shows only the finished page, so the in-flight state is tested here, over a
plain dict standing in for `st.session_state`.
"""

from typing import Any

from demo_user import DEMO_USERS
from pending_search import (
    PendingSearch,
    finish_search,
    request_search,
    search_running,
    started_search,
)

SEARCH = PendingSearch(
    actor=DEMO_USERS[0], patient_id="SYNTH-PT-001", max_trials=10, radius_miles=100.0
)
OTHER = PendingSearch(
    actor=DEMO_USERS[1], patient_id="SYNTH-PT-002", max_trials=5, radius_miles=50.0
)


def test_a_requested_search_is_running_until_it_finishes() -> None:
    state: dict[str | int, Any] = {}
    assert not search_running(state)

    assert request_search(state, SEARCH)
    assert search_running(state)
    assert started_search(state) == SEARCH

    finish_search(state)
    assert not search_running(state)
    assert started_search(state) is None


def test_pressing_search_again_while_one_runs_starts_nothing() -> None:
    state: dict[str | int, Any] = {}
    request_search(state, SEARCH)

    assert not request_search(state, OTHER)
    assert started_search(state) == SEARCH


def test_finishing_without_a_running_search_is_harmless() -> None:
    state: dict[str | int, Any] = {}
    finish_search(state)
    assert not search_running(state)
