"""Two-connection test for the row lock in ``GrievanceService.assign``.

Every other test in this suite runs inside a transaction that is rolled back,
which is the right default. A lock test cannot use that fixture: the second
connection has to be a different transaction, and it has to see committed rows,
otherwise there is nothing to lock and nothing to wait for. So this test owns
its rows, commits, and deletes them in teardown.

What it proves: while one transaction holds a complaint and is assigning it, a
second assignment waits, and when it returns it describes the settled row. The
lock is what stops two officers from assigning the same complaint at once and
each being told a different story about who owns it.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.modules.departments.models import Department
from app.modules.grievances.models import Grievance, GrievanceStatus, GrievanceStatusHistory
from app.modules.grievances.repository import GrievanceRepository
from app.modules.grievances.schemas import GrievanceAssignmentUpdate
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
    """A committed complaint, its reporter, an officer and two departments.

    Everything is removed afterwards. Nothing in the complaint's timeline is
    written by this test — assigning is not a status change — but the history
    rows are deleted anyway, so the cleanup stays correct if that ever changes.
    """
    suffix = uuid.uuid4().hex[:8]
    reporter = User(email=f"assign-reporter-{suffix}@example.com", full_name="Asha Rao")
    officer = User(
        email=f"assign-officer-{suffix}@example.com",
        full_name="Meera Iyer",
        role=UserRole.OFFICER,
    )
    first_department = Department(name="Public Works Department", code=f"pwd-{suffix}")
    second_department = Department(name="Water Board", code=f"water-{suffix}")

    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add_all([reporter, officer, first_department, second_department])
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
        await session.commit()

        ids = {
            "grievance": grievance.id,
            "reporter": reporter.id,
            "officer": officer.id,
            "first_department": first_department.id,
            "second_department": second_department.id,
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
            await session.execute(
                delete(Department).where(
                    Department.id.in_([ids["first_department"], ids["second_department"]])
                )
            )
            await session.commit()


async def assigned_department(engine: AsyncEngine, grievance_id: uuid.UUID) -> uuid.UUID | None:
    """The department on the committed row, read on a fresh connection."""
    async with AsyncSession(engine) as session:
        return await session.scalar(
            select(Grievance.department_id).where(Grievance.id == grievance_id)
        )


async def test_a_second_assignment_waits_for_the_open_lock(
    engine: AsyncEngine, seeded: dict[str, uuid.UUID]
) -> None:
    """While one transaction holds the row, the other cannot take it over."""
    first = AsyncSession(engine, expire_on_commit=False)
    second = AsyncSession(engine, expire_on_commit=False)
    try:
        locked = await GrievanceRepository(first).get_for_update(seeded["grievance"])
        assert locked is not None
        # Assign it, but keep the transaction open, so the lock is held.
        locked.department_id = seeded["first_department"]
        await first.flush()

        pending = asyncio.create_task(
            GrievanceService(second).assign(
                grievance_id=seeded["grievance"],
                payload=GrievanceAssignmentUpdate(
                    department_id=seeded["second_department"],
                    assigned_officer_id=seeded["officer"],
                ),
            )
        )

        # If the row were not locked, this request would have finished already.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(pending), LOCK_WAIT_SECONDS)
        assert not pending.done()

        await first.commit()
        result = await asyncio.wait_for(pending, 10)

        # The waiting assignment ran after the first one, and its response
        # describes that settled row.
        assert result.department_id == seeded["second_department"]
        assert result.assigned_officer_id == seeded["officer"]
    finally:
        await first.close()
        await second.close()

    assert await assigned_department(engine, seeded["grievance"]) == seeded["second_department"]
