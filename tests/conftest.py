"""Shared test fixtures.

Database strategy: a real PostgreSQL, never SQLite. The schema uses enums,
``timestamptz`` and (soon) ``pgvector`` — SQLite would happily pass tests that
Postgres rejects, so it would test the wrong thing.

Two ways to get a database:

* **Default:** testcontainers starts a throwaway ``postgres:16-alpine`` for the
  test session. Nothing to install, nothing left behind.
* **Escape hatch:** if ``TEST_DATABASE_URL`` is set, that database is used
  instead — the pattern CI systems use when they provide a service container.

Isolation: the schema is migrated **once** per session, then every test runs
inside a transaction that is rolled back, so tests cannot see each other's rows
and no cleanup code is needed.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.db.session import get_db

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Settings require a JWT signing key, and it must be present before anything
# constructs Settings. Providing a known test-only value here means the suite
# does not depend on the developer's .env or on the shell that launched pytest.
os.environ.setdefault("JWT_SECRET_KEY", "test-only-jwt-secret-key-0123456789abcdef")

# NOTE: ``app.main`` is imported inside the ``client`` fixture, not here.
# ``app/main.py`` builds a module-level ``app = create_app()``, which reads the
# settings — so importing it needs DATABASE_URL to exist. Importing it lazily,
# after ``migrated_database`` has pointed the process at the test database,
# keeps the app's production-friendly "config at import" behaviour without
# making collection depend on a prepared environment.


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """Where the tests point. Container by default, env override if provided."""
    override = os.environ.get("TEST_DATABASE_URL")
    if override:
        yield override
        return

    # Imported lazily so the default path costs nothing when an override is used.
    # ``testcontainers.community.*`` is the current location; the old module
    # ``testcontainers.postgres`` is a shim that raises a DeprecationWarning,
    # which ``-W error::Warning`` would turn into a failure.
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as postgres:
        yield postgres.get_connection_url()


@pytest.fixture(scope="session")
def migrated_database(database_url: str) -> Iterator[str]:
    """Apply migrations once, and make the whole process use this database.

    ``DATABASE_URL`` is set for the process because ``alembic/env.py`` reads the
    URL from ``Settings`` — the same code path production uses. That is what
    makes the test run a genuine check of the migration wiring rather than a
    parallel configuration that could drift.
    """
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = database_url
    get_settings.cache_clear()

    alembic_config = Config(str(PROJECT_ROOT / "alembic.ini"))
    alembic_config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    command.upgrade(alembic_config, "head")

    yield database_url

    get_settings.cache_clear()
    if previous is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = previous


@pytest.fixture
async def db_engine(migrated_database: str) -> AsyncIterator[AsyncEngine]:
    """A per-test engine.

    Function-scoped on purpose: asyncpg connections belong to the event loop that
    created them, and pytest-asyncio gives each test its own loop. NullPool means
    no connection is reused across loops.
    """
    engine = create_async_engine(migrated_database, poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Session bound to a transaction that is rolled back after the test."""
    async with db_engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(bind=connection, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()


@pytest.fixture
async def client(db_session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """HTTP client against the real app, with ``get_db`` routed to the test session."""
    from app.main import create_app

    app = create_app()

    async def _override_get_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client

    app.dependency_overrides.clear()
