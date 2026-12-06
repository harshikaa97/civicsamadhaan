"""Database layer tests: migrations applied, ORM round trip, fixture isolation."""

from __future__ import annotations

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.health.models import HealthCheck


async def test_database_is_at_migration_head(db_session: AsyncSession) -> None:
    result = await db_session.execute(text("SELECT version_num FROM alembic_version"))
    versions = result.scalars().all()

    assert len(versions) == 1
    assert versions[0]


async def test_health_check_round_trip(db_session: AsyncSession) -> None:
    row = HealthCheck(note="round trip")
    db_session.add(row)
    await db_session.flush()

    # checked_at is a server-side default, so it only exists after a refresh.
    await db_session.refresh(row)

    stored = await db_session.scalar(select(HealthCheck).where(HealthCheck.note == "round trip"))

    assert stored is not None
    assert stored.id == row.id
    # timestamptz: the value comes back timezone-aware, in UTC.
    assert stored.checked_at.tzinfo is not None
    assert stored.checked_at.utcoffset() is not None


async def test_round_trip_row_was_rolled_back(db_session: AsyncSession) -> None:
    """Runs after the round-trip test, and must not see the row it inserted.

    This asserts on that specific row rather than on ``count(*) == 0``: with
    TEST_DATABASE_URL the database is not guaranteed to be empty (it may be a
    shared service container), and a test that assumes an empty table fails for
    the wrong reason. Rollback isolation should be provable regardless.
    """
    stored = await db_session.scalar(select(HealthCheck).where(HealthCheck.note == "round trip"))
    total = await db_session.scalar(select(func.count()).select_from(HealthCheck))

    assert stored is None
    assert total is not None  # sanity: the table is queryable
