from collections.abc import AsyncIterator

from sqlalchemy import MetaData, NullPool
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings

# Deterministic constraint/index names. Without this Postgres invents names (e.g. `trials_pkey`),
# and Alembic autogenerate cannot reliably alter or drop unnamed constraints in later migrations.
# `column_0_N_name` joins every column, keeping composite natural keys and association tables
# unambiguous; SQLAlchemy truncates names past Postgres' 63-char limit deterministically.
NAMING_CONVENTION: dict[str, str] = {
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
}


class Base(DeclarativeBase):
    """Declarative base for all ORM entities in `app/models/`."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _build_engine() -> AsyncEngine:
    settings = get_settings()
    # Bound parameters are clinical values; keep them out of exception messages (and so logs).
    if settings.ENVIRONMENT == "test":
        # pytest-asyncio gives every test its own event loop, and asyncpg connections are bound
        # to the loop that opened them; a pool would hand a dead-loop connection to the next test.
        return create_async_engine(settings.DATABASE_URL, poolclass=NullPool, hide_parameters=True)
    return create_async_engine(settings.DATABASE_URL, pool_pre_ping=True, hide_parameters=True)


engine = _build_engine()

# expire_on_commit=False keeps loaded attributes usable after commit without implicit async IO.
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """Request-scoped Unit of Work: commit once on success, roll back on any exception."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
