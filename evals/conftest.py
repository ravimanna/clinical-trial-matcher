"""Shared test infrastructure: an isolated, migrated Postgres database with per-test rollback.

Import-time block (below) runs before pytest imports any test module, so `app.core.database`
builds its engine against the test database (with NullPool, see `_build_engine`). Every code
path in the test process — routers, services, and job-style `AsyncSessionLocal()` blocks —
therefore talks to `<db>_test`, never the development database.

Fixtures:
    migrated_database     session  drop → create → `alembic upgrade head` once per run (lazy:
                                   only requested by DB tests, so unit tests run without Postgres)
    db_connection         function one connection inside an outer transaction, rolled back after
    db_session            function production-configured AsyncSession bound to that transaction;
                                   `commit()` only releases a SAVEPOINT, so nothing persists
    db_session_override   function drop-in replacement for `get_db_session` in
                                   `app.dependency_overrides`, sharing `db_session`
    app_client            function factory: `async with app_client(overrides, setup=...) as c:`
                                   gives an ASGI client for a fresh app with no database; `setup`
                                   registers test-only routes before the first request
    api_client            function the same factory, with the app also wired to `db_session`
    restore_logging       autouse  `create_app()` reconfigures the root logger; put it back after
                                   every test so log capture never depends on test order
"""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import NullPool, make_url, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine

from app.core.config import Settings, get_settings
from evals.helpers import SAFE_TEST_DATABASE, ApiClientFactory, is_disposable_test_database

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MAINTENANCE_DATABASE = "postgres"


def _resolve_test_database_url() -> URL:
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return make_url(explicit)
    # Settings() directly (not get_settings) so the lru_cache isn't primed with dev values.
    dev_url = make_url(Settings().DATABASE_URL)  # pyright: ignore[reportCallIssue]
    return dev_url.set(database=f"{dev_url.database}_test")


# Pinned first: ENVIRONMENT is required, and this process is a test run whatever .env says.
os.environ["ENVIRONMENT"] = "test"
TEST_DATABASE_URL = _resolve_test_database_url()
# Destructive setup (DROP DATABASE) is only ever allowed against an obviously disposable name.
if not is_disposable_test_database(TEST_DATABASE_URL.database):
    raise pytest.UsageError(
        f"Refusing to run: test database {TEST_DATABASE_URL.database!r} must match "
        f"{SAFE_TEST_DATABASE.pattern!r} because the suite drops and recreates it."
    )

os.environ["DATABASE_URL"] = TEST_DATABASE_URL.render_as_string(hide_password=False)
get_settings.cache_clear()

# Imported only after the environment is pinned so the module-level engine targets the test DB.
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.core.database import AsyncSessionLocal, engine  # noqa: E402


async def _recreate_test_database() -> None:
    admin_engine = create_async_engine(
        TEST_DATABASE_URL.set(database=MAINTENANCE_DATABASE),
        isolation_level="AUTOCOMMIT",  # CREATE/DROP DATABASE cannot run inside a transaction
        poolclass=NullPool,
    )
    name = TEST_DATABASE_URL.database  # validated against _SAFE_TEST_DATABASE above
    try:
        async with admin_engine.connect() as connection:
            await connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            await connection.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin_engine.dispose()


def _upgrade_to_head() -> None:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def migrated_database() -> None:
    """A freshly created test database at Alembic head, shared by the whole test session.

    Recreated every run so tests always exercise the full migration chain from an empty
    database. It is left in place afterwards for post-failure inspection.
    """
    try:
        asyncio.run(_recreate_test_database())
    except OSError as exc:
        pytest.fail(
            f"Postgres unreachable at {TEST_DATABASE_URL.render_as_string()}; "
            f"start it with `docker compose up -d postgres`. ({exc})",
            pytrace=False,
        )
    _upgrade_to_head()


@pytest.fixture
async def db_connection(migrated_database: None) -> AsyncIterator[AsyncConnection]:
    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            yield connection
        finally:
            await transaction.rollback()


@pytest.fixture
async def db_session(db_connection: AsyncConnection) -> AsyncIterator[AsyncSession]:
    # Same factory (expire_on_commit/autoflush) as production; only the binding differs.
    session = AsyncSessionLocal(bind=db_connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        await session.close()


@pytest.fixture
def db_session_override(
    db_session: AsyncSession,
) -> Callable[[], AsyncIterator[AsyncSession]]:
    """Use as `app.dependency_overrides[get_db_session] = db_session_override`.

    Mirrors `get_db_session`'s commit/rollback semantics, but against savepoints inside the
    per-test transaction, so HTTP-level tests and direct assertions share one session.
    """

    async def _override() -> AsyncIterator[AsyncSession]:
        try:
            yield db_session
            await db_session.commit()
        except Exception:
            await db_session.rollback()
            raise

    return _override


@pytest.fixture
def app_client() -> ApiClientFactory:
    """Build an in-process HTTP client for a fresh app, without touching the database.

    `overrides` are `{dependency: replacement}` pairs; `setup(app)` runs before the first request
    (e.g. to register `/_test/*` routes). The one place an ASGI client is wired up.
    """
    from app.main import create_app  # after env pinning, like the imports above

    def _refuse_live_network(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected live request under test: {request.url}")

    @asynccontextmanager
    async def _client(
        overrides: Mapping[Callable[..., Any], Callable[..., Any]] | None = None,
        *,
        setup: Callable[[FastAPI], None] | None = None,
    ) -> AsyncIterator[httpx.AsyncClient]:
        app = create_app()
        # ASGITransport skips the lifespan, which owns the pooled HTTP client. Stand in for it
        # with one that refuses every request, so a dependency that merely builds an upstream
        # client still resolves, and a request a test forgot to fake fails loudly.
        app.state.http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(_refuse_live_network)
        )
        if setup is not None:
            setup(app)
        app.dependency_overrides.update(overrides or {})
        # raise_app_exceptions=False: assert on the 500 ProblemDetails instead of re-raising.
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client

    return _client


@pytest.fixture
def api_client(
    app_client: ApiClientFactory,
    db_session_override: Callable[[], AsyncIterator[AsyncSession]],
) -> ApiClientFactory:
    """`app_client` for a fresh app sharing the per-test `db_session`.

    Arrange data must be committed before the first request.
    """
    from app.core.database import get_db_session  # after env pinning, like the imports above

    def _client(
        overrides: Mapping[Callable[..., Any], Callable[..., Any]] | None = None,
        *,
        setup: Callable[[FastAPI], None] | None = None,
    ) -> AbstractAsyncContextManager[httpx.AsyncClient]:
        return app_client({get_db_session: db_session_override, **(overrides or {})}, setup=setup)

    return _client


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """configure_logging() rewires the root logger; put it back so later tests are unaffected."""
    from app.core.logging import THIRD_PARTY_LOG_LEVEL_FLOORS

    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    saved_floors = {name: logging.getLogger(name).level for name in THIRD_PARTY_LOG_LEVEL_FLOORS}
    yield
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)
    for name, level in saved_floors.items():
        logging.getLogger(name).setLevel(level)
