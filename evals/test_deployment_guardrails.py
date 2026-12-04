"""Deployment configuration guardrails (docker-compose.yml)."""

import re
from pathlib import Path

COMPOSE_FILE = Path(__file__).resolve().parents[1] / "docker-compose.yml"
_PUBLISHED_PORT = re.compile(r'^\s*-\s*"?([^"\s]+:\d+(?::\d+)?)"?\s*$')
_LOOPBACK_PREFIX = "127.0.0.1:"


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
