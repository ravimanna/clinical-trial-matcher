"""Deployment and CI configuration guardrails (docker-compose.yml, .github/workflows/ci.yml).

Both files are checked as plain text, so the guardrails need no YAML parser.
"""

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = PROJECT_ROOT / "docker-compose.yml"
CI_WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"
_PUBLISHED_PORT = re.compile(r'^\s*-\s*"?([^"\s]+:\d+(?::\d+)?)"?\s*$')
_LOOPBACK_PREFIX = "127.0.0.1:"
_IMAGE = re.compile(r"^\s*image:\s*['\"]?([^'\"\s]+)", re.MULTILINE)

# The CLAUDE.md §6 verification gates, as CI must run them: from the lock file, every check,
# and migrations from an empty database before the drift check.
CI_GATES = (
    "uv sync --locked",
    "ruff check .",
    "ruff format --check .",
    "pyright",
    "alembic upgrade head",
    "alembic check",
    "pytest",
)
# Live tests call a paid external API; a per-push run must never opt into them.
_LIVE_OPT_INS = (
    re.compile(r"-m\s+['\"]?live\b"),
    re.compile(r"OPENAI_API_KEY"),
)


def find_network_exposed_ports(compose_text: str) -> list[str]:
    """Published port mappings (under `ports:`) that do not bind to loopback only."""
    exposed: list[str] = []
    in_ports = False
    for line in compose_text.splitlines():
        stripped = line.strip()
        if stripped.endswith(":") and not stripped.startswith("-"):
            in_ports = stripped == "ports:"
            continue
        match = _PUBLISHED_PORT.match(line) if in_ports else None
        if match and not match.group(1).startswith(_LOOPBACK_PREFIX):
            exposed.append(match.group(1))
    return exposed


def workflow_triggers(workflow_text: str) -> dict[str, list[str]]:
    """Each event under the top-level `on:` key, with any filters (`branches:`, `paths:`) on it."""
    triggers: dict[str, list[str]] = {}
    in_on = False
    current: str | None = None
    for line in workflow_text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        key = line.strip().split(":", 1)[0].strip("'\"")
        if indent == 0:
            in_on = key == "on"
            continue
        if not in_on:
            continue
        if indent == 2:
            current = key
            triggers[current] = []
        elif current is not None and indent == 4:
            triggers[current].append(key)
    return triggers


def missing_ci_gates(workflow_text: str) -> list[str]:
    return [gate for gate in CI_GATES if gate not in workflow_text]


def live_test_opt_ins(workflow_text: str) -> list[str]:
    return [p.pattern for p in _LIVE_OPT_INS if p.search(workflow_text)]


def images(text: str) -> set[str]:
    return set(_IMAGE.findall(text))


def test_local_database_is_published_on_loopback_only() -> None:
    # The dev database uses a well-known password; it must not be reachable from the network.
    assert find_network_exposed_ports(COMPOSE_FILE.read_text(encoding="utf-8")) == []


def test_port_guardrail_flags_a_network_exposed_mapping() -> None:
    compose = (
        "services:\n  db:\n    ports:\n"
        '      - "5432:5432"\n'
        '      - "127.0.0.1:6543:5432"\n'
        "    volumes:\n      - data:/var/lib/data\n"
    )

    assert find_network_exposed_ports(compose) == ["5432:5432"]


def test_ci_runs_on_every_push_and_pull_request() -> None:
    # A story branch must show red or green before its pull request exists, so pushes to every
    # branch run, unfiltered.
    triggers = workflow_triggers(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert triggers.get("push") == []
    assert "pull_request" in triggers


def test_ci_runs_every_verification_gate() -> None:
    assert missing_ci_gates(CI_WORKFLOW.read_text(encoding="utf-8")) == []


def test_ci_never_opts_into_live_tests() -> None:
    assert live_test_opt_ins(CI_WORKFLOW.read_text(encoding="utf-8")) == []


def test_ci_database_image_matches_local_compose() -> None:
    # CI and local development must run the same PostgreSQL + pgvector, or a migration can pass
    # in one and fail in the other.
    compose_images = images(COMPOSE_FILE.read_text(encoding="utf-8"))
    assert compose_images
    assert images(CI_WORKFLOW.read_text(encoding="utf-8")) == compose_images


def test_ci_trigger_guardrail_flags_filtered_or_missing_events() -> None:
    workflow = (
        "name: CI\non:\n  push:\n    branches: [main]\n"
        "jobs:\n  checks:\n    runs-on: ubuntu-latest\n"
    )
    assert workflow_triggers(workflow) == {"push": ["branches"]}


def test_ci_gate_guardrail_flags_a_missing_gate() -> None:
    workflow = (
        "steps:\n  - run: uv sync --locked\n  - run: uv run ruff check .\n  - run: uv run pytest\n"
    )
    assert missing_ci_gates(workflow) == [
        "ruff format --check .",
        "pyright",
        "alembic upgrade head",
        "alembic check",
    ]


def test_ci_live_guardrail_flags_opting_in() -> None:
    workflow = (
        "env:\n  OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}\n"
        "steps:\n  - run: uv run pytest -m live\n"
    )
    assert len(live_test_opt_ins(workflow)) == 2
    assert live_test_opt_ins("steps:\n  - run: uv run pytest\n") == []


def test_ci_image_guardrail_flags_a_mismatch() -> None:
    workflow = "services:\n  postgres:\n    image: postgres:16\n"
    assert images(workflow) == {"postgres:16"} != {"pgvector/pgvector:pg16"}
