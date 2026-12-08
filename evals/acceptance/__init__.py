"""Acceptance tests: one module per user story, owned by the tester.

Each module is named `test_us_<n>_<m>_<slug>.py` after its story in docs/user-stories.md and is
written black-box through the HTTP API from that story's acceptance criteria and contract, before
the code exists. Developers do not edit these tests: if one looks wrong, raise it with the tester
and agree the fix (CLAUDE.md §5, docs/development-process.md).
"""
