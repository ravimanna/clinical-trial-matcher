"""Deliberately failing test: proves CI turns a pull request red. Never merge."""


def test_ci_gate_demo_fails_on_purpose() -> None:
    assert False, "deliberate failure to prove the CI gate"
