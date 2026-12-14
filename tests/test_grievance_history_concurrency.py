"""Two-connection tests for the row lock in ``GrievanceService.update_status``.

Every other test in this suite runs inside a transaction that is rolled back,
which is the right default. A lock test cannot use that fixture: the second
connection has to be a different transaction, and it has to see committed rows,
otherwise there is nothing to lock and nothing to wait for. So these tests own
their rows, commit, and delete them in teardown.

What they prove:

* a second update waits while the first holds the row, and
* the trail stays a chain — the second officer's entry starts where the first
  one ended, not where the complaint started.

Without ``SELECT ... FOR UPDATE`` the second statement reads the status as it was
before the first commit, and both rows would claim to leave ``submitted``.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import joinedload
from sqlalchemy.pool import NullPool

from app.modules.grievances.models import Grievance, GrievanceStatus, GrievanceStatusHistory
from app.modules.grievances.repository import GrievanceRepository
from app.modules.grievances.service import GrievanceService
from app.modules.users.models import User, UserRole

# Long enough that a local database would have answered if it were not blocked,
# short enough to keep the suite fast.
LOCK_WAIT_SECONDS = 0.5


@pytest.fixture
async def engine(migrated_database: str) -> AsyncIterator[AsyncEngine]:
    """An engine of its own, with one connection per session.

    ``NullPool`` is required for the same reason as in the shared fixtures:
    asyncpg connections belong to the event loop that created them.
    """
    database_engine = create_async_engine(migrated_database, poolclass=NullPool)
    try:
        yield database_engine
    finally:
        await database_engine.dispose()


@pytest.fixture
async def seeded(engine: AsyncEngine) -> AsyncIterator[dict[str, uuid.UUID]]:
    """A committed complaint, its reporter and an officer, removed afterwards."""
    reporter = User(email=f"lock-reporter-{uuid.uuid4()}@example.com", full_name="Asha Rao")
    officer = User(
        email=f"lock-officer-{uuid.uuid4()}@example.com",
        full_name="Meera Iyer",
        role=UserRole.OFFICER,
    )

    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add_all([reporter, officer])
        await session.flush()

        submitted = await session.scalar(
            select(GrievanceStatus).where(GrievanceStatus.code == "submitted")
        )
        assert submitted is not None

        grievance = Grievance(
            title="Pothole on MG Road",
            description="A deep pothole near the bus stop.",
            reporter_id=reporter.id,
            status_id=submitted.id,
        )
        session.add(grievance)
        await session.flush()

        # The filing entry, as create() writes it.
        session.add(
            GrievanceStatusHistory(
                grievance_id=grievance.id,
                to_status_id=submitted.id,
                changed_by_id=reporter.id,
            )
        )
        await session.commit()

        ids = {
            "grievance": grievance.id,
            "reporter": reporter.id,
            "officer": officer.id,
        }

    try:
        yield ids
    finally:
        async with AsyncSession(engine) as session:
            await session.execute(
                delete(GrievanceStatusHistory).where(
                    GrievanceStatusHistory.grievance_id == ids["grievance"]
                )
            )
            await session.execute(delete(Grievance).where(Grievance.id == ids["grievance"]))
            await session.execute(
                delete(User).where(User.id.in_([ids["reporter"], ids["officer"]]))
            )
            await session.commit()


async def status_row(engine: AsyncEngine, code: str) -> GrievanceStatus:
    async with AsyncSession(engine) as session:
        status = await session.scalar(select(GrievanceStatus).where(GrievanceStatus.code == code))
        assert status is not None
        return status


async def timeline(engine: AsyncEngine, grievance_id: uuid.UUID) -> list[tuple[str | None, str]]:
    """The trail as (from_code, to_code) pairs, oldest first."""
    async with AsyncSession(engine) as session:
        rows = (
            await session.execute(
                select(GrievanceStatusHistory)
                .where(GrievanceStatusHistory.grievance_id == grievance_id)
                .options(
                    joinedload(GrievanceStatusHistory.from_status),
                    joinedload(GrievanceStatusHistory.to_status),
                )
                .order_by(GrievanceStatusHistory.created_at, GrievanceStatusHistory.id)
            )
        ).scalars()
        return [
            (
                row.from_status.code if row.from_status is not None else None,
                row.to_status.code,
            )
            for row in rows
        ]


async def test_a_second_update_waits_for_the_open_lock(
    engine: AsyncEngine, seeded: dict[str, uuid.UUID]
) -> None:
    """While one transaction holds the row, the other cannot read it."""
    under_review = await status_row(engine, "under_review")

    first = AsyncSession(engine, expire_on_commit=False)
    second = AsyncSession(engine, expire_on_commit=False)
    try:
        locked = await GrievanceRepository(first).get_for_update(seeded["grievance"])
        assert locked is not None
        # Change the status but keep the transaction open, so the lock is held.
        locked.status_id = under_review.id
        await first.flush()

        officer = await second.get(User, seeded["officer"])
        assert officer is not None
        pending = asyncio.create_task(
            GrievanceService(second).update_status(
                grievance_id=seeded["grievance"],
                status_code="resolved",
                actor=officer,
            )
        )

        # If the row were not locked, this request would have finished already.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(pending), LOCK_WAIT_SECONDS)
        assert not pending.done()

        await first.commit()
        updated = await asyncio.wait_for(pending, 10)

        assert updated.status.code == "resolved"
    finally:
        await first.close()
        await second.close()


async def test_overlapping_updates_leave_a_chain_not_two_starts(
    engine: AsyncEngine, seeded: dict[str, uuid.UUID]
) -> None:
    """The second officer builds on the first change instead of overwriting it.

    This is the failure the lock exists to prevent: without it, the second entry
    would read ``submitted`` as the previous status and the trail would contain
    two rows that both start there.
    """
    under_review = await status_row(engine, "under_review")

    first = AsyncSession(engine, expire_on_commit=False)
    second = AsyncSession(engine, expire_on_commit=False)
    try:
        repository = GrievanceRepository(first)
        locked = await repository.get_for_update(seeded["grievance"])
        assert locked is not None
        officer = await first.get(User, seeded["officer"])
        assert officer is not None

        # The first officer's whole change, flushed but not committed.
        from_status = await repository.get_status_by_id(locked.status_id)
        assert from_status is not None
        locked.status_id = under_review.id
        await repository.add_history(
            grievance=locked,
            from_status=from_status,
            to_status=under_review,
            changed_by=officer,
        )
        await first.flush()

        acting_officer = await second.get(User, seeded["officer"])
        assert acting_officer is not None
        pending = asyncio.create_task(
            GrievanceService(second).update_status(
                grievance_id=seeded["grievance"],
                status_code="resolved",
                actor=acting_officer,
            )
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(pending), LOCK_WAIT_SECONDS)

        await first.commit()
        await asyncio.wait_for(pending, 10)
    finally:
        await first.close()
        await second.close()

    assert await timeline(engine, seeded["grievance"]) == [
        (None, "submitted"),
        ("submitted", "under_review"),
        ("under_review", "resolved"),
    ]


async def test_two_officers_choosing_the_same_status_write_one_entry(
    engine: AsyncEngine, seeded: dict[str, uuid.UUID]
) -> None:
    """The waiting request re-reads the status, sees its own target, and stops.

    Without the lock this would be a race in the other direction: both requests
    read ``submitted``, both decide the change is needed, and the trail grows a
    second, identical entry.
    """
    under_review = await status_row(engine, "under_review")

    first = AsyncSession(engine, expire_on_commit=False)
    second = AsyncSession(engine, expire_on_commit=False)
    try:
        repository = GrievanceRepository(first)
        locked = await repository.get_for_update(seeded["grievance"])
        assert locked is not None
        officer = await first.get(User, seeded["officer"])
        assert officer is not None

        from_status = await repository.get_status_by_id(locked.status_id)
        assert from_status is not None
        locked.status_id = under_review.id
        await repository.add_history(
            grievance=locked,
            from_status=from_status,
            to_status=under_review,
            changed_by=officer,
        )
        await first.flush()

        acting_officer = await second.get(User, seeded["officer"])
        assert acting_officer is not None
        pending = asyncio.create_task(
            GrievanceService(second).update_status(
                grievance_id=seeded["grievance"],
                status_code="under_review",
                actor=acting_officer,
            )
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(pending), LOCK_WAIT_SECONDS)

        await first.commit()
        result = await asyncio.wait_for(pending, 10)

        # Succeeded, but changed nothing.
        assert result.status_id == under_review.id
    finally:
        await first.close()
        await second.close()

    assert await timeline(engine, seeded["grievance"]) == [
        (None, "submitted"),
        ("submitted", "under_review"),
    ]
