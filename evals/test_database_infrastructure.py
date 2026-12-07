"""Proves the test database infrastructure in conftest.py behaves as documented.

These run against real Postgres (`docker compose up -d postgres`). Tables are created inside the
per-test transaction, so the DDL itself is rolled back too — no models are required.
"""

from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from sqlalchemy import NullPool, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core import database
from app.core.config import get_settings
from app.core.database import AsyncSessionLocal, Base, engine, get_db_session
from app.core.dependencies import DbSessionDep
from app.core.exceptions import DomainError, ExternalIntegrationError
from evals.helpers import ApiClientFactory, is_disposable_test_database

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


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_process_is_pinned_to_disposable_test_database() -> None:
    settings = get_settings()

    assert settings.ENVIRONMENT == "test"
    assert engine.url.database is not None and engine.url.database.endswith("_test")
    assert isinstance(engine.pool, NullPool)


def _alembic_heads() -> list[str]:
    return ScriptDirectory.from_config(Config(str(PROJECT_ROOT / "alembic.ini"))).get_heads()


def test_migration_chain_has_a_single_head() -> None:
    # Two heads (parallel branches) make `alembic upgrade head` ambiguous.
    assert len(_alembic_heads()) == 1


async def test_schema_is_migrated_to_head(db_session: AsyncSession) -> None:
    version = await db_session.execute(text("SELECT version_num FROM alembic_version"))
    extension = await db_session.execute(
        text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
    )

    assert [version.scalar_one()] == _alembic_heads()
    assert extension.scalar_one_or_none() == 1


@pytest.mark.parametrize("table", sorted(Base.metadata.tables))
async def test_tables_exist_at_head(db_session: AsyncSession, table: str) -> None:
    result = await db_session.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table})

    assert result.scalar_one() is True


def _schema_drift(session: Session) -> list[Any]:
    context = MigrationContext.configure(
        session.connection(), opts={"compare_type": True, "compare_server_default": True}
    )
    return compare_metadata(context, Base.metadata)


async def test_models_match_the_migrated_schema(db_session: AsyncSession) -> None:
    # The in-suite twin of `alembic check`: a model change without a migration fails here.
    assert await db_session.run_sync(_schema_drift) == []


async def test_drift_check_detects_a_column_missing_from_migrations(
    db_session: AsyncSession,
) -> None:
    # Negative control: drop a mapped column inside the per-test transaction (rolled back).
    await db_session.execute(text("ALTER TABLE facilities DROP COLUMN zip_code"))

    drift = await db_session.run_sync(_schema_drift)

    # Each op is (kind, schema, table, column).
    assert [(op[0], op[2], op[3].name) for op in drift] == [
        ("add_column", "facilities", "zip_code")
    ]


async def test_criteria_embedding_is_a_pgvector_column(db_session: AsyncSession) -> None:
    result = await db_session.execute(
        text(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = 'study_criteria_embeddings'::regclass AND attname = 'embedding'"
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


def _add_probe_routes(app: FastAPI) -> None:
    @app.post("/_test/probe")
    async def insert_probe(session: DbSessionDep) -> None:
        await session.execute(text(f"INSERT INTO {PROBE_TABLE} (note) VALUES ('ok')"))

    @app.post("/_test/probe-then-fail/{failure}")
    async def insert_then_fail(failure: str, session: DbSessionDep) -> None:
        await session.execute(text(f"INSERT INTO {PROBE_TABLE} (note) VALUES ('doomed')"))
        raise _FAILURES[failure]


@pytest.fixture
async def uow_client(
    db_session: AsyncSession, api_client: ApiClientFactory
) -> AsyncIterator[httpx.AsyncClient]:
    await _create_probe_table(db_session)
    # Arrange data must be committed (savepoint released) *before* the request; otherwise it
    # shares the request's savepoint and a rollback under test would also undo the arrangement.
    await db_session.commit()
    async with api_client(setup=_add_probe_routes) as client:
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


def _add_save_chart_route(app: FastAPI) -> None:
    @app.post("/_test/save-chart")
    async def save_chart(session: DbSessionDep) -> None:
        await session.execute(text("SELECT CAST(:v AS integer)"), {"v": CLINICAL_VALUE})


async def test_database_error_reaches_no_log_line_or_response(
    api_client: ApiClientFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    # create_app() binds the JSON log handler to the (captured) stdout, so every log line the
    # request produces, from the middleware or the re-raised copy, is inspected here.
    async with api_client(setup=_add_save_chart_route) as client:
        response = await client.post("/_test/save-chart")

    logged = capsys.readouterr().out
    assert response.status_code == 500
    assert CLINICAL_VALUE not in response.text
    assert "request.failed" in logged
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
