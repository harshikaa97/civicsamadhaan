"""Database access for grievances and their statuses.

Queries only, and it never commits — the service owns the transaction, as in
every other module.

Both read queries eager-load ``Grievance.status``. That is not a performance
tweak: ``status`` is a lazy relationship, and touching a lazy relationship while
FastAPI serialises the response raises ``MissingGreenlet``, because no async
context is active at that point. Loading it with the row keeps the API layer
free of database concerns.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.modules.grievances.models import Grievance, GrievanceStatus


class GrievanceRepository:
    """Reads and writes for ``grievances`` and its status lookup table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, grievance_id: uuid.UUID) -> Grievance | None:
        statement = (
            select(Grievance)
            .where(Grievance.id == grievance_id)
            .options(joinedload(Grievance.status))
        )
        return await self._session.scalar(statement)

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


__all__ = ["GrievanceRepository"]
