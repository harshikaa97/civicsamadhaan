"""Grievance business logic.

Four use cases, one per route. The service decides who is allowed to do what,
which values are accepted and when to commit; the router only parses and returns.

Role checks do not live here. Authorisation is a request concern in this
codebase — the route declares ``require_roles(...)`` and this layer receives a
user that is already allowed to act. The exception is a **row-level** rule, such
as "a citizen may read only their own complaint's timeline". That depends on the
row, not on the token's role, so it belongs here: ``list_history`` decides it,
and the route stays a plain reading of the caller.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.departments.repository import DepartmentRepository
from app.modules.grievances.errors import (
    GrievanceNotFoundError,
    InvalidAssigneeError,
    InvalidDepartmentError,
    InvalidStatusError,
)
from app.modules.grievances.models import Grievance, GrievanceStatusHistory
from app.modules.grievances.repository import GrievanceRepository
from app.modules.grievances.schemas import GrievanceAssignmentUpdate, GrievanceCreate
from app.modules.users.models import User, UserRole
from app.modules.users.repository import UserRepository

# Every new complaint starts here. Named once, so the status filter in reports
# and this default cannot drift apart.
DEFAULT_STATUS_CODE = "submitted"

# The roles that own workflow work: they may change a status, assign a complaint
# and read any timeline. Named once so the four checks cannot drift apart.
STAFF_ROLES = (UserRole.OFFICER, UserRole.ADMIN)


class GrievanceService:
    """Use cases that operate on grievances."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._grievances = GrievanceRepository(session)
        self._departments = DepartmentRepository(session)
        self._users = UserRepository(session)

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
        # Filing is the first event in the timeline. Without this row, a
        # complaint's history would begin with the first officer action, and
        # "when was this filed, and by whom?" would be unanswerable from the
        # trail. ``from_status`` is None: nothing preceded it.
        await self._grievances.add_history(
            grievance=grievance,
            from_status=None,
            to_status=status,
            changed_by=reporter,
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

    async def update_status(
        self,
        *,
        grievance_id: uuid.UUID,
        status_code: str,
        actor: User,
    ) -> Grievance:
        """Move a complaint to another status, and record who did it.

        Deliberately unrestricted beyond "the code exists": there is no
        transition map yet, because the allowed moves are policy the city has to
        decide (may an officer reopen a closed complaint?). A map invented here
        would be a guess. What this method does guarantee is that the status
        exists, that a repeat request is harmless, and that the trail is true.

        The row is locked (``get_for_update``) before anything else, so two
        officers pressing at once take turns instead of both reading the same
        starting status. The lock lasts until the commit below — the only work
        inside it is a few statements against the same database.

        Everything that decides the new history row is read *after* the lock:
        the row itself, the status it leaves, and the status it enters. A value
        read before the lock is exactly the stale value the lock exists to
        avoid.
        """
        grievance = await self._grievances.get_for_update(grievance_id)
        if grievance is None:
            raise GrievanceNotFoundError(grievance_id)

        status = await self._grievances.get_status_by_code(status_code)
        if status is None:
            raise InvalidStatusError(status_code, await self._grievances.list_status_codes())

        if grievance.status_id == status.id:
            # Idempotent: setting the current status is a successful no-op. A
            # retried request, or two officers picking the same status, must not
            # fail, and must not add a row that claims something happened. No
            # write, so no commit either — the lock is released when the request
            # session closes.
            #
            # Re-read before returning: the locked row carries no relationships,
            # and building the response from it would touch the lazy ``status``
            # in sync code and raise MissingGreenlet.
            unchanged = await self._grievances.get(grievance_id)
            assert unchanged is not None  # the row was locked a statement ago
            return unchanged

        # The status it is leaving, read after the lock so it cannot be stale.
        # The foreign key guarantees the row exists, so a miss here is a broken
        # database rather than a client error.
        from_status = await self._grievances.get_status_by_id(grievance.status_id)
        assert from_status is not None
        grievance.status = status
        await self._grievances.add_history(
            grievance=grievance,
            from_status=from_status,
            to_status=status,
            changed_by=actor,
        )
        await self._session.commit()

        # ``updated_at`` has ``onupdate=func.now()``, so its new value exists only
        # in the database. SQLAlchemy expires the attribute after the UPDATE, and
        # reading it while FastAPI serialises would try to run a query outside an
        # async context — the MissingGreenlet failure. Re-reading the row (with
        # ``status`` eager-loaded) costs one SELECT and returns a complete object.
        refreshed = await self._grievances.get(grievance_id)
        assert refreshed is not None  # the row was there a statement ago
        return refreshed

    async def list_queue(
        self,
        *,
        status_code: str | None,
        department_id: uuid.UUID | None,
        unassigned: bool | None,
        limit: int,
        offset: int,
    ) -> list[Grievance]:
        """Every complaint, filtered for the officer queue.

        The status filter is a code from the client, so it is checked against the
        status table first: a code that does not exist gets the same 400 as a bad
        status change, which tells the caller what the valid codes are.

        A department id is used as-is. An id nobody recognises matches no rows,
        and an empty page is a better answer than an error for a filter — unlike
        an assignment, where a wrong id would write a reference that cannot work.

        There is no per-officer restriction: every officer may see and act on
        every complaint until assignment rules and department scoping are decided.
        """
        status_id = None
        if status_code is not None:
            status = await self._grievances.get_status_by_code(status_code)
            if status is None:
                raise InvalidStatusError(status_code, await self._grievances.list_status_codes())
            status_id = status.id

        return await self._grievances.list_queue(
            status_id=status_id,
            department_id=department_id,
            unassigned=unassigned,
            limit=limit,
            offset=offset,
        )

    async def assign(
        self,
        *,
        grievance_id: uuid.UUID,
        payload: GrievanceAssignmentUpdate,
    ) -> Grievance:
        """Set the department and the officer that own a complaint.

        The body states both values, so this one method covers assignment,
        reassignment and unassignment. Nothing is recorded in the status history:
        that table is the trail of status decisions, and moving work to a
        department is a different fact. Editing the complaint's words is not the
        same decision either, which is why the body has only these two fields.

        The row is locked first, like a status change, so two officers assigning
        at once take turns and the response describes a settled row. The lock
        also means the department and officer checks happen against a complaint
        that cannot change under them.

        The status is left alone. Turning an assignment into ``assigned`` is a
        transition rule, and those are policy for milestone 3.
        """
        grievance = await self._grievances.get_for_update(grievance_id)
        if grievance is None:
            raise GrievanceNotFoundError(grievance_id)

        # Retired departments keep their old complaints but take no new work, so
        # the check asks for an *active* one.
        if payload.department_id is not None:
            department = await self._departments.get_active_by_id(payload.department_id)
            if department is None:
                raise InvalidDepartmentError(payload.department_id)

        # The assignee has to be somebody who can act on a complaint. A citizen
        # id here would create work nobody can see.
        if payload.assigned_officer_id is not None:
            officer = await self._users.get_by_id(payload.assigned_officer_id)
            if officer is None or not officer.is_active or officer.role not in STAFF_ROLES:
                raise InvalidAssigneeError(payload.assigned_officer_id)

        if (
            grievance.department_id == payload.department_id
            and grievance.assigned_officer_id == payload.assigned_officer_id
        ):
            # Nothing to write. The lock is released when the request session
            # closes, and the row is re-read because the locked object carries no
            # relationships to serialise.
            unchanged = await self._grievances.get(grievance_id)
            assert unchanged is not None  # the row was locked a statement ago
            return unchanged

        # By id, not by relationship: assigning the relationship would make
        # SQLAlchemy load the other side to keep both in sync, inside async code.
        grievance.department_id = payload.department_id
        grievance.assigned_officer_id = payload.assigned_officer_id
        await self._session.commit()

        # ``updated_at`` is set by the database, so the ORM value is stale after
        # the UPDATE; re-reading returns the row the response needs.
        refreshed = await self._grievances.get(grievance_id)
        assert refreshed is not None  # the row was there a statement ago
        return refreshed

    async def list_history(
        self,
        *,
        grievance_id: uuid.UUID,
        viewer: User,
    ) -> list[GrievanceStatusHistory]:
        """A complaint's timeline, as far as this caller may see it.

        The rule is about the row, not the route: the reporter may read their own
        complaint's history, officers and admins may read any. Everyone else gets
        404, not 403, because 403 would confirm that the id names a real record —
        information a caller who may not read the record has no business having.
        """
        reporter_id = await self._grievances.get_reporter_id(grievance_id)
        if reporter_id is None or not self._may_read(viewer, reporter_id):
            raise GrievanceNotFoundError(grievance_id)

        return await self._grievances.list_history(grievance_id)

    @staticmethod
    def _may_read(viewer: User, reporter_id: uuid.UUID) -> bool:
        """True if ``viewer`` may read the history of a complaint filed by
        ``reporter_id``.

        Staff see everything; a citizen sees only their own complaints. The role
        comes from the database row the token was resolved against, so a token
        that claims ``officer`` does not widen this.
        """
        return viewer.role in STAFF_ROLES or viewer.id == reporter_id


__all__ = ["DEFAULT_STATUS_CODE", "STAFF_ROLES", "GrievanceService"]
