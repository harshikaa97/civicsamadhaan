"""Model-level tests: schema shape, constraints and relationships.

These are not API tests. They check the things a TypeScript-style type system
would not catch and that a missing migration would break: do the tables and
constraints actually exist in Postgres, does the seed data arrive, and do the
ORM relationships navigate in both directions.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.departments.models import Department
from app.modules.grievances.models import Grievance, GrievanceStatus
from app.modules.users.models import User, UserRole


async def _status(session: AsyncSession, code: str = "submitted") -> GrievanceStatus:
    result = await session.execute(select(GrievanceStatus).where(GrievanceStatus.code == code))
    return result.scalar_one()


async def _department(session: AsyncSession, code: str = "PWD") -> Department:
    department = Department(name="Public Works Department", code=code)
    session.add(department)
    await session.flush()
    return department


async def _user(session: AsyncSession, email: str, role: UserRole = UserRole.CITIZEN) -> User:
    user = User(email=email, full_name="Test Person", role=role)
    session.add(user)
    await session.flush()
    return user


# --- schema -----------------------------------------------------------------


@pytest.mark.parametrize("table", ["departments", "users", "grievance_statuses", "grievances"])
async def test_table_exists(db_session: AsyncSession, table: str) -> None:
    result = await db_session.execute(
        text("SELECT to_regclass(CAST(:name AS text))"), {"name": table}
    )
    assert result.scalar_one() == table


async def test_health_checks_table_is_gone(db_session: AsyncSession) -> None:
    """The scaffold table from the first milestone is dropped by a migration.

    Asserted here so a stray autogenerate that recreates it from a leftover
    model fails loudly.
    """
    result = await db_session.execute(
        text("SELECT to_regclass(CAST(:name AS text))"), {"name": "health_checks"}
    )
    assert result.scalar_one() is None


async def test_named_constraints_exist(db_session: AsyncSession) -> None:
    """Constraint names come from the project's naming convention, not Postgres.

    If this breaks, a later migration cannot drop or alter the constraint by
    name — the failure that naming conventions exist to prevent.
    """
    result = await db_session.execute(
        text("SELECT conname FROM pg_constraint WHERE conrelid = 'grievances'::regclass")
    )
    names = set(result.scalars())

    assert "pk_grievances" in names
    assert "ck_grievances_title_not_blank" in names
    assert {
        "fk_grievances_status_id_grievance_statuses",
        "fk_grievances_department_id_departments",
        "fk_grievances_reporter_id_users",
        "fk_grievances_assigned_officer_id_users",
    } <= names


async def test_status_rows_are_seeded(db_session: AsyncSession) -> None:
    result = await db_session.execute(
        select(GrievanceStatus.code).order_by(GrievanceStatus.sort_order)
    )
    codes = list(result.scalars())

    assert codes == [
        "submitted",
        "under_review",
        "assigned",
        "in_progress",
        "resolved",
        "rejected",
        "closed",
    ]


async def test_terminal_flag_only_on_final_states(db_session: AsyncSession) -> None:
    result = await db_session.execute(
        select(GrievanceStatus.code).where(GrievanceStatus.is_terminal.is_(True))
    )
    assert set(result.scalars()) == {"resolved", "rejected", "closed"}


# --- defaults and constraints -----------------------------------------------


async def test_ids_and_timestamps_are_generated(db_session: AsyncSession) -> None:
    department = Department(name="Public Works Department", code="PWD")
    db_session.add(department)
    await db_session.flush()
    await db_session.refresh(department)

    assert isinstance(department.id, uuid.UUID)
    assert department.created_at is not None
    assert department.updated_at is not None
    # Stored as an aware UTC instant, never a naive local time.
    assert department.created_at.tzinfo is not None


async def test_user_role_defaults_to_citizen(db_session: AsyncSession) -> None:
    user = User(email="default-role@example.com", full_name="Default Role")
    db_session.add(user)
    await db_session.flush()
    assert user.role is UserRole.CITIZEN


async def test_email_is_normalised(db_session: AsyncSession) -> None:
    user = await _user(db_session, "  Mixed.Case@Example.COM  ")
    assert user.email == "mixed.case@example.com"


async def test_duplicate_email_is_rejected(db_session: AsyncSession) -> None:
    await _user(db_session, "duplicate@example.com")

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await _user(db_session, "DUPLICATE@example.com")


async def test_blank_title_is_rejected(db_session: AsyncSession) -> None:
    status = await _status(db_session)
    reporter = await _user(db_session, "blank-title@example.com")

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                Grievance(
                    title="   ",
                    description="No title text",
                    status_id=status.id,
                    reporter_id=reporter.id,
                )
            )
            await db_session.flush()


# --- relationships ----------------------------------------------------------


async def test_grievance_links_all_four_models(db_session: AsyncSession) -> None:
    """One row that touches every relationship, navigated from both sides."""
    status = await _status(db_session)
    department = await _department(db_session)
    reporter = await _user(db_session, "citizen@example.com")
    officer = await _user(db_session, "officer@example.com", role=UserRole.OFFICER)

    grievance = Grievance(
        title="Pothole on MG Road",
        description="A deep pothole near the bus stop.",
        status_id=status.id,
        department_id=department.id,
        reporter_id=reporter.id,
        assigned_officer_id=officer.id,
    )
    db_session.add(grievance)
    await db_session.flush()

    # Relationships are lazy by default, and touching an unloaded one in async
    # code raises MissingGreenlet instead of silently doing IO. Load exactly the
    # links this test reads.
    await db_session.refresh(grievance, ["status", "department", "reporter", "assigned_officer"])
    await db_session.refresh(department, ["grievances"])
    await db_session.refresh(status, ["grievances"])
    await db_session.refresh(reporter, ["reported_grievances", "assigned_grievances"])
    await db_session.refresh(officer, ["reported_grievances", "assigned_grievances"])

    # Forward: grievance -> the other three tables.
    assert grievance.status.id == status.id
    assert grievance.department is not None
    assert grievance.department.code == "PWD"
    assert grievance.reporter.email == "citizen@example.com"
    assert grievance.assigned_officer is not None
    assert grievance.assigned_officer.role is UserRole.OFFICER

    # Reverse: the collections on the other side are populated.
    assert [g.id for g in department.grievances] == [grievance.id]
    assert [g.id for g in status.grievances] == [grievance.id]
    assert [g.id for g in reporter.reported_grievances] == [grievance.id]
    assert [g.id for g in officer.assigned_grievances] == [grievance.id]

    # The reporter and the officer are distinct links, not the same one twice.
    assert reporter.assigned_grievances == []
    assert officer.reported_grievances == []


async def test_grievance_without_department_or_officer_is_valid(db_session: AsyncSession) -> None:
    """Both are assigned later, so an untriaged complaint must insert cleanly."""
    status = await _status(db_session, "under_review")
    reporter = await _user(db_session, "untriaged@example.com")

    grievance = Grievance(
        title="Streetlight not working",
        description="The light outside house 12 has been dark for a week.",
        status_id=status.id,
        reporter_id=reporter.id,
    )
    db_session.add(grievance)
    await db_session.flush()
    await db_session.refresh(grievance)

    assert grievance.department_id is None
    assert grievance.assigned_officer_id is None
    assert grievance.department is None
    assert grievance.assigned_officer is None
