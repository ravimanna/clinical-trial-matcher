"""Proves the test database infrastructure in conftest.py behaves as documented.

These run against real Postgres (`docker compose up -d postgres`). Tables are created inside the
per-test transaction, so the DDL itself is rolled back too — no models are required.
"""

import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from pathlib import Path
from typing import cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import NullPool, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import database
from app.core.config import get_settings
from app.core.database import AsyncSessionLocal, engine, get_db_session
from app.core.dependencies import DbSessionDep
from app.core.exceptions import DomainError, ExternalIntegrationError
from app.main import create_app
from evals.helpers import is_disposable_test_database

PROBE_TABLE = "infrastructure_probe"
# One failure of each kind a request can end with: business rule, upstream, unexpected.
_FAILURES: dict[str, Exception] = {
    "rule": DomainError("Business rule rejected the write."),
    "upstream": ExternalIntegrationError("Registry API timed out."),
    "crash": RuntimeError("Unexpected failure after the write."),
}


async def _probe_table_exists(session: AsyncSession) -> bool:
    result = await session.execute(text(f"SELECT to_regclass('{PROBE_TABLE}') IS NOT NULL"))
    return bool(result.scalar_one())


async def _create_probe_table(session: AsyncSession) -> None:
    await session.execute(text(f"CREATE TABLE {PROBE_TABLE} (id serial PRIMARY KEY, note text)"))


async def _probe_row_count(session: AsyncSession) -> int:
    result = await session.execute(text(f"SELECT count(*) FROM {PROBE_TABLE}"))
    return int(result.scalar_one())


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


def test_process_is_pinned_to_disposable_test_database() -> None:
    settings = get_settings()

    assert settings.ENVIRONMENT == "test"
    assert engine.url.database is not None and engine.url.database.endswith("_test")
    assert isinstance(engine.pool, NullPool)


async def test_schema_is_migrated_to_head(db_session: AsyncSession) -> None:
    version = await db_session.execute(text("SELECT version_num FROM alembic_version"))
    extension = await db_session.execute(
        text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
    )

    assert version.scalar_one() == "0005_model_reported_confidence"
    assert extension.scalar_one_or_none() == 1


@pytest.mark.parametrize(
    "table",
    [
        "studies",
        "facilities",
        "study_facilities",
        "audit_logs",
        "synthetic_patients",
        "trial_matches",
    ],
)
async def test_tables_exist_at_head(db_session: AsyncSession, table: str) -> None:
    result = await db_session.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table})

    assert result.scalar_one() is True


async def test_criteria_embedding_is_a_pgvector_column(db_session: AsyncSession) -> None:
    result = await db_session.execute(
        text(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = 'studies'::regclass AND attname = 'criteria_embedding'"
        )
    )

    assert result.scalar_one() == "vector(1536)"


# Two runs of one test on two different event loops: whichever runs second proves that the
# first one's committed DDL + data were rolled back, and that NullPool survives the loop change.
@pytest.mark.parametrize("run", ["first", "second"])
async def test_each_test_starts_clean_even_after_commit(db_session: AsyncSession, run: str) -> None:
    assert not await _probe_table_exists(db_session)

    await _create_probe_table(db_session)
    await db_session.execute(text(f"INSERT INTO {PROBE_TABLE} (note) VALUES (:n)"), {"n": run})
    await db_session.commit()  # releases a SAVEPOINT only; the outer transaction still rolls back

    assert await _probe_row_count(db_session) == 1


async def test_job_style_session_reaches_test_database(migrated_database: None) -> None:
    # Non-HTTP entrypoints open AsyncSessionLocal() directly; they must also hit <db>_test.
    async with AsyncSessionLocal() as session, session.begin():
        result = await session.execute(text("SELECT current_database()"))

    assert result.scalar_one() == engine.url.database


@pytest.fixture
async def uow_client(
    db_session: AsyncSession,
    db_session_override: Callable[[], AsyncIterator[AsyncSession]],
) -> AsyncIterator[httpx.AsyncClient]:
    await _create_probe_table(db_session)
    # Arrange data must be committed (savepoint released) *before* the request; otherwise it
    # shares the request's savepoint and a rollback under test would also undo the arrangement.
    await db_session.commit()
    app: FastAPI = create_app()

    @app.post("/_test/probe")
    async def insert_probe(session: DbSessionDep) -> None:
        await session.execute(text(f"INSERT INTO {PROBE_TABLE} (note) VALUES ('ok')"))

    @app.post("/_test/probe-then-fail/{failure}")
    async def insert_then_fail(failure: str, session: DbSessionDep) -> None:
        await session.execute(text(f"INSERT INTO {PROBE_TABLE} (note) VALUES ('doomed')"))
        raise _FAILURES[failure]

    app.dependency_overrides[get_db_session] = db_session_override
    # raise_app_exceptions=False: Starlette re-raises unhandled errors after the 500 response.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_request_unit_of_work_commits_on_success(
    uow_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    response = await uow_client.post("/_test/probe")

    assert response.status_code == 200
    assert await _probe_row_count(db_session) == 1


CLINICAL_VALUE = "HER2 POSITIVE; Hemoglobin 13.1"


async def test_engine_hides_bound_parameters_in_errors(db_session: AsyncSession) -> None:
    with pytest.raises(DBAPIError) as caught:
        await db_session.execute(text("SELECT CAST(:v AS integer)"), {"v": CLINICAL_VALUE})

    assert "[parameters:" not in str(caught.value)
    assert "hide_parameters=True" in str(caught.value)


async def test_database_error_reaches_no_log_line_or_response(
    db_session: AsyncSession,
    db_session_override: Callable[[], AsyncIterator[AsyncSession]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    # create_app() binds the JSON log handler to the (captured) stdout, so every log line the
    # request produces, from the middleware or the re-raised copy, is inspected here.
    app: FastAPI = create_app()

    @app.post("/_test/save-chart")
    async def save_chart(session: DbSessionDep) -> None:
        await session.execute(text("SELECT CAST(:v AS integer)"), {"v": CLINICAL_VALUE})

    app.dependency_overrides[get_db_session] = db_session_override
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/_test/save-chart")

    logged = capsys.readouterr().out
    assert response.status_code == 500
    assert CLINICAL_VALUE not in response.text
    assert "request.unhandled_exception" in logged
    assert "DBAPIError" in logged
    assert CLINICAL_VALUE not in logged


@pytest.mark.parametrize(("failure", "status"), [("rule", 400), ("upstream", 502), ("crash", 500)])
async def test_request_unit_of_work_rolls_back_on_any_failure(
    uow_client: httpx.AsyncClient, db_session: AsyncSession, failure: str, status: int
) -> None:
    response = await uow_client.post(f"/_test/probe-then-fail/{failure}")

    assert response.status_code == status
    assert await _probe_row_count(db_session) == 0


# --- get_db_session itself ---------------------------------------------------------------------
# The HTTP tests above swap in db_session_override (savepoints inside the per-test transaction),
# so these drive the production dependency directly against a recording stand-in session.


class _RecordingSession:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __aenter__(self) -> "_RecordingSession":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self.calls.append("close")

    async def commit(self) -> None:
        self.calls.append("commit")

    async def rollback(self) -> None:
        self.calls.append("rollback")


@pytest.fixture
def recording_session(monkeypatch: pytest.MonkeyPatch) -> _RecordingSession:
    session = _RecordingSession()
    monkeypatch.setattr(database, "AsyncSessionLocal", lambda: session)
    return session


def _unit_of_work() -> AsyncGenerator[AsyncSession, None]:
    return cast(AsyncGenerator[AsyncSession, None], get_db_session())


async def test_get_db_session_commits_once_on_success(recording_session: _RecordingSession) -> None:
    unit_of_work = _unit_of_work()
    assert await anext(unit_of_work) is recording_session

    with pytest.raises(StopAsyncIteration):
        await anext(unit_of_work)

    assert recording_session.calls == ["commit", "close"]


@pytest.mark.parametrize("failure", sorted(_FAILURES))
async def test_get_db_session_rolls_back_and_reraises_on_any_failure(
    recording_session: _RecordingSession, failure: str
) -> None:
    unit_of_work = _unit_of_work()
    await anext(unit_of_work)

    with pytest.raises(type(_FAILURES[failure])):
        await unit_of_work.athrow(_FAILURES[failure])

    assert recording_session.calls == ["rollback", "close"]


@pytest.mark.parametrize("name", ["app_db_test", "trials_test"])
def test_disposable_test_database_names_are_accepted(name: str) -> None:
    assert is_disposable_test_database(name)


@pytest.mark.parametrize("name", ["app_db", "app_db_test_backup", "test", "", None, "App_db_test"])
def test_non_disposable_database_names_are_refused(name: str | None) -> None:
    # Proves the guard that stops the suite from dropping a real database, without ever
    # pointing the suite at one.
    assert not is_disposable_test_database(name)
