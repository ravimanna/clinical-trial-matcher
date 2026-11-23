"""Proves the test database infrastructure in conftest.py behaves as documented.

These run against real Postgres (`docker compose up -d postgres`). Tables are created inside the
per-test transaction, so the DDL itself is rolled back too — no models are required.
"""

from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import NullPool, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import AsyncSessionLocal, engine, get_db_session
from app.core.dependencies import DbSessionDep
from app.core.exceptions import DomainError
from app.main import create_app

PROBE_TABLE = "infrastructure_probe"


async def _probe_table_exists(session: AsyncSession) -> bool:
    result = await session.execute(text(f"SELECT to_regclass('{PROBE_TABLE}') IS NOT NULL"))
    return bool(result.scalar_one())


async def _create_probe_table(session: AsyncSession) -> None:
    await session.execute(text(f"CREATE TABLE {PROBE_TABLE} (id serial PRIMARY KEY, note text)"))


async def _probe_row_count(session: AsyncSession) -> int:
    result = await session.execute(text(f"SELECT count(*) FROM {PROBE_TABLE}"))
    return int(result.scalar_one())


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

    assert version.scalar_one() == "0003_synthetic_patients"
    assert extension.scalar_one_or_none() == 1


@pytest.mark.parametrize("table", ["studies", "facilities", "study_facilities", "audit_logs"])
async def test_phase1_tables_exist_at_head(db_session: AsyncSession, table: str) -> None:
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

    @app.post("/_test/probe-then-fail")
    async def insert_then_fail(session: DbSessionDep) -> None:
        await session.execute(text(f"INSERT INTO {PROBE_TABLE} (note) VALUES ('doomed')"))
        raise DomainError("Business rule rejected the write.")

    app.dependency_overrides[get_db_session] = db_session_override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_request_unit_of_work_commits_on_success(
    uow_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    response = await uow_client.post("/_test/probe")

    assert response.status_code == 200
    assert await _probe_row_count(db_session) == 1


async def test_request_unit_of_work_rolls_back_on_domain_error(
    uow_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    response = await uow_client.post("/_test/probe-then-fail")

    assert response.status_code == 400
    assert await _probe_row_count(db_session) == 0
