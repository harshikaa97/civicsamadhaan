"""Database access for departments.

Queries only, and it never commits: the caller owns the transaction, as in every
other module. Departments have no endpoints yet, so this file exists for the one
use case that needs them — assigning a complaint to a department that can
actually do the work.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.departments.models import Department


class DepartmentRepository:
    """Reads for the ``departments`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_active_by_id(self, department_id: uuid.UUID) -> Department | None:
        """Return a department that exists **and** is active, or ``None``.

        Inactive means retired: a grievance may keep pointing at it, but no new
        work should be routed there. Filtering in the query rather than in the
        service keeps the rule in one place and avoids loading rows that will be
        rejected anyway.
        """
        return await self._session.scalar(
            select(Department).where(
                Department.id == department_id,
                Department.is_active.is_(True),
            )
        )


__all__ = ["DepartmentRepository"]
