"""Database access for grievances, their statuses and their status history.

Queries only, and it never commits — the service owns the transaction, as in
every other module.

The read queries eager-load the relationships they need (``Grievance.status``,
and the three links on a history row). That is not a performance tweak: those
relationships are lazy, and touching a lazy relationship while FastAPI serialises
the response raises ``MissingGreenlet``, because no async context is active at
that point. Loading them with the row keeps the API layer free of database
concerns.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.modules.grievances.models import Grievance, GrievanceStatus, GrievanceStatusHistory
from app.modules.users.models import User


class GrievanceRepository:
    """Reads and writes for ``grievances``, its statuses and its status history."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, grievance_id: uuid.UUID) -> Grievance | None:
        statement = (
            select(Grievance)
            .where(Grievance.id == grievance_id)
            .options(joinedload(Grievance.status))
        )
        return await self._session.scalar(statement)

    async def get_for_update(self, grievance_id: uuid.UUID) -> Grievance | None:
        """Read a grievance and lock its row until the transaction ends.

        Used by the one use case that must not interleave with itself: a status
        change. Two officers updating the same complaint at the same time would
        otherwise both read ``submitted`` and both write a history row starting
        there, so the trail would say the complaint left a status that another
        row says it also left. The lock makes the second request wait, and
        PostgreSQL re-reads the row after the wait, so it builds on the first
        officer's change instead of overwriting the knowledge of it.

        **No eager loading, and so no join.** A ``FOR UPDATE`` query that also
        joins is a trap: when this statement waits for another transaction and
        then re-reads the row, PostgreSQL returned the joined status columns as
        NULL in testing. ``grievance.status`` arrived empty and the history row
        lost its ``from_status``. One plain row, locked, is all this method
        promises; the caller loads the status it needs afterwards.

        The lock is held until the service commits, so nothing slow may run in
        between.
        """
        statement = select(Grievance).where(Grievance.id == grievance_id).with_for_update()
        return await self._session.scalar(statement)

    async def get_reporter_id(self, grievance_id: uuid.UUID) -> uuid.UUID | None:
        """Who filed a complaint, or ``None`` if no such grievance exists.

        A deliberately narrow query: answering "may this caller read it?" needs
        one column, not the row and its status.
        """
        return await self._session.scalar(
            select(Grievance.reporter_id).where(Grievance.id == grievance_id)
        )

    async def list_for_reporter(
        self,
        reporter_id: uuid.UUID,
        *,
        limit: int,
        offset: int,
    ) -> list[Grievance]:
        """One page of a single citizen's complaints, newest first.

        The filter is on ``reporter_id``, not on anything the client sends, so
        "my complaints" cannot be widened into "everybody's complaints" by a
        query parameter.

        ``created_at`` alone is not a stable sort: two complaints filed in the
        same millisecond could swap places between pages, and one row would be
        seen twice. The id is the tiebreaker.
        """
        statement = (
            select(Grievance)
            .where(Grievance.reporter_id == reporter_id)
            .options(joinedload(Grievance.status))
            .order_by(Grievance.created_at.desc(), Grievance.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self._session.execute(statement)
        return list(result.scalars().all())

    async def list_queue(
        self,
        *,
        status_id: uuid.UUID | None,
        department_id: uuid.UUID | None,
        unassigned: bool | None,
        limit: int,
        offset: int,
    ) -> list[Grievance]:
        """One page of every complaint, narrowed by the filters that were sent.

        Staff only: the route enforces that, and this method has no reporter
        filter to widen. A ``None`` filter means "do not narrow on this"; an
        unknown ``department_id`` simply matches nothing, which is the honest
        answer for a filter rather than an error.

        Same ordering rule as the citizen list — ``created_at DESC`` with the id
        as tiebreaker — so paging cannot repeat a row when timestamps collide.
        ``status`` is eager-loaded because the response schema reads it.
        """
        statement = select(Grievance).options(joinedload(Grievance.status))

        if status_id is not None:
            statement = statement.where(Grievance.status_id == status_id)
        if department_id is not None:
            statement = statement.where(Grievance.department_id == department_id)
        if unassigned is True:
            statement = statement.where(Grievance.assigned_officer_id.is_(None))
        elif unassigned is False:
            statement = statement.where(Grievance.assigned_officer_id.is_not(None))

        statement = (
            statement.order_by(Grievance.created_at.desc(), Grievance.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self._session.execute(statement)
        return list(result.scalars().all())

    async def create(
        self,
        *,
        title: str,
        description: str,
        reporter_id: uuid.UUID,
        status: GrievanceStatus,
    ) -> Grievance:
        """Insert a complaint and flush so it has an id and defaults.

        The caller passes the ``GrievanceStatus`` row rather than an id: it had
        to load that row anyway to validate the code, and assigning the
        relationship leaves ``grievance.status`` ready to serialise with no
        second query.
        """
        grievance = Grievance(
            title=title,
            description=description,
            reporter_id=reporter_id,
            status=status,
        )
        self._session.add(grievance)
        await self._session.flush()
        return grievance

    async def get_status_by_id(self, status_id: uuid.UUID) -> GrievanceStatus | None:
        """One status row by primary key.

        Used to name the status a complaint is leaving. ``Session.get`` serves it
        from the identity map when it is already loaded, which is the case for
        the seeded statuses.
        """
        return await self._session.get(GrievanceStatus, status_id)

    async def get_status_by_code(self, code: str) -> GrievanceStatus | None:
        """Look up one status row by its stable code.

        ``code`` is compared exactly. Codes are lower snake case in the seed
        data, and the schema has already trimmed the input.
        """
        return await self._session.scalar(
            select(GrievanceStatus).where(GrievanceStatus.code == code)
        )

    async def list_status_codes(self) -> list[str]:
        """Every valid code, in display order.

        Used only to build the message of an ``invalid_status`` error, so a
        client that guessed wrong is told what it could have sent.
        """
        result = await self._session.execute(
            select(GrievanceStatus.code).order_by(GrievanceStatus.sort_order)
        )
        return list(result.scalars())

    async def add_history(
        self,
        *,
        grievance: Grievance,
        from_status: GrievanceStatus | None,
        to_status: GrievanceStatus,
        changed_by: User,
    ) -> GrievanceStatusHistory:
        """Append one row to a grievance's timeline.

        The caller passes the grievance and the statuses it already loaded, and
        the ids are copied onto the new row directly. Assigning the relationships
        instead would make SQLAlchemy consider loading ``grievance.history`` to
        keep both sides in sync — a lazy load inside an async method.

        ``flush`` not ``commit``: the row and the status change must land in the
        same transaction, so a failed update cannot leave a history row behind.
        """
        entry = GrievanceStatusHistory(
            grievance_id=grievance.id,
            from_status_id=from_status.id if from_status is not None else None,
            to_status_id=to_status.id,
            changed_by_id=changed_by.id,
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def list_history(self, grievance_id: uuid.UUID) -> list[GrievanceStatusHistory]:
        """A grievance's timeline, newest first.

        ``created_at`` alone is not a stable sort: two changes made in the same
        millisecond could swap places between calls, and a client would show
        them in a different order each reload. The id is the tiebreaker.
        """
        statement = (
            select(GrievanceStatusHistory)
            .where(GrievanceStatusHistory.grievance_id == grievance_id)
            .options(
                joinedload(GrievanceStatusHistory.from_status),
                joinedload(GrievanceStatusHistory.to_status),
                joinedload(GrievanceStatusHistory.changed_by),
            )
            .order_by(
                GrievanceStatusHistory.created_at.desc(),
                GrievanceStatusHistory.id.desc(),
            )
        )
        result = await self._session.execute(statement)
        return list(result.scalars().all())


__all__ = ["GrievanceRepository"]
