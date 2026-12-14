"""Grievance business logic.

Three use cases, one per route. The service decides who is allowed to do what,
which values are accepted and when to commit; the router only parses and returns.

No role checks live here. Authorisation is a request concern in this codebase —
the route declares ``require_roles(...)`` and this layer receives a user that is
already allowed to act. The one exception would be row-level ownership ("only
the reporter may..."), which is a data question and would belong here; none of
these three use cases needs it.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.grievances.errors import GrievanceNotFoundError, InvalidStatusError
from app.modules.grievances.models import Grievance
from app.modules.grievances.repository import GrievanceRepository
from app.modules.grievances.schemas import GrievanceCreate
from app.modules.users.models import User

# Every new complaint starts here. Named once, so the status filter in reports
# and this default cannot drift apart.
DEFAULT_STATUS_CODE = "submitted"


class GrievanceService:
    """Use cases that operate on grievances."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._grievances = GrievanceRepository(session)

    async def create(self, *, reporter: User, payload: GrievanceCreate) -> Grievance:
        """File a complaint on behalf of the signed-in user.

        Two things are decided here, not by the client:

        * **The reporter.** It comes from the token, never from the body, so a
          citizen cannot file a complaint in somebody else's name.
        * **The status.** Always ``submitted``. Letting the client choose would
          let them file a complaint that is already ``resolved``.
        """
        status = await self._grievances.get_status_by_code(DEFAULT_STATUS_CODE)
        if status is None:
            # The seed rows are part of the schema's definition. Missing ones mean
            # a migration never ran, so this is a broken deployment, not a client
            # error: raise an unexpected error and let the 500 handler log it.
            raise RuntimeError(
                f"grievance status {DEFAULT_STATUS_CODE!r} is missing; has the seed migration run?"
            )

        grievance = await self._grievances.create(
            title=payload.title,
            description=payload.description,
            reporter_id=reporter.id,
            status=status,
        )
        await self._session.commit()
        return grievance

    async def list_mine(self, *, reporter: User, limit: int, offset: int) -> list[Grievance]:
        """One page of the caller's own complaints.

        There is no "all complaints" variant yet. An officer's queue needs
        filters and assignment, and giving it a separate route later keeps this
        one's meaning stable for citizens.
        """
        return await self._grievances.list_for_reporter(reporter.id, limit=limit, offset=offset)

    async def update_status(self, *, grievance_id: uuid.UUID, status_code: str) -> Grievance:
        """Move a complaint to another status.

        Deliberately unrestricted beyond "the code exists": there is no
        transition map yet, because the allowed moves are policy the city has to
        decide (may an officer reopen a closed complaint?). A map invented here
        would be a guess. What this method does guarantee is that the status
        exists and that a repeat request is harmless.
        """
        grievance = await self._grievances.get(grievance_id)
        if grievance is None:
            raise GrievanceNotFoundError(grievance_id)

        status = await self._grievances.get_status_by_code(status_code)
        if status is None:
            raise InvalidStatusError(status_code, await self._grievances.list_status_codes())

        if grievance.status_id == status.id:
            # Idempotent: setting the current status is a successful no-op. A
            # retried request, or two officers picking the same status, must not
            # fail. No write, so no commit either.
            return grievance

        grievance.status = status
        await self._session.commit()

        # ``updated_at`` has ``onupdate=func.now()``, so its new value exists only
        # in the database. SQLAlchemy expires the attribute after the UPDATE, and
        # reading it while FastAPI serialises would try to run a query outside an
        # async context — the MissingGreenlet failure. Re-reading the row (with
        # ``status`` eager-loaded) costs one SELECT and returns a complete object.
        refreshed = await self._grievances.get(grievance_id)
        assert refreshed is not None  # the row was there a statement ago
        return refreshed


__all__ = ["DEFAULT_STATUS_CODE", "GrievanceService"]
