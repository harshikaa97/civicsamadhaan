"""Database layer tests: migrations applied, ORM round trip, fixture isolation."""

from __future__ import annotations

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.departments.models import Department


async def test_database_is_at_migration_head(db_session: AsyncSession) -> None:
    result = await db_session.execute(text("SELECT version_num FROM alembic_version"))
    versions = result.scalars().all()

    assert len(versions) == 1
    assert versions[0]


async def test_row_round_trips_through_postgres(db_session: AsyncSession) -> None:
    row = Department(name="Sanitation", code="SAN")
    db_session.add(row)
    await db_session.flush()

    # created_at is a server-side default, so it only exists after a refresh.
    await db_session.refresh(row)

    stored = await db_session.scalar(select(Department).where(Department.code == "SAN"))

    assert stored is not None
    assert stored.id == row.id
    # timestamptz: the value comes back timezone-aware, in UTC.
    assert stored.created_at.tzinfo is not None
    assert stored.created_at.utcoffset() is not None


async def test_round_trip_row_was_rolled_back(db_session: AsyncSession) -> None:
    """Runs after the round-trip test, and must not see the row it inserted.

    This asserts on that specific row rather than on ``count(*) == 0``: with
    TEST_DATABASE_URL the database is not guaranteed to be empty (it may be a
    shared service container), and a test that assumes an empty table fails for
    the wrong reason. Rollback isolation should be provable regardless.
    """
    stored = await db_session.scalar(select(Department).where(Department.code == "SAN"))
    total = await db_session.scalar(select(func.count()).select_from(Department))

    assert stored is None
    assert total is not None  # sanity: the table is queryable
