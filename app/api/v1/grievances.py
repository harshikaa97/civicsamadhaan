"""Grievance endpoints.

The endpoint layer stays thin: parse, delegate, return. Authorisation is
declared here with ``CurrentUserDep`` and ``require_roles``, because it is a
property of the route — who may call this URL — not of the business rule.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep, require_roles
from app.db.session import get_db
from app.modules.grievances.models import Grievance
from app.modules.grievances.schemas import (
    GrievanceAssignmentUpdate,
    GrievanceCreate,
    GrievanceHistoryEntry,
    GrievanceHistoryList,
    GrievanceList,
    GrievanceRead,
    GrievanceStatusUpdate,
)
from app.modules.grievances.service import GrievanceService
from app.modules.users.models import User, UserRole

router = APIRouter(prefix="/grievances", tags=["grievances"])


def get_grievance_service(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> GrievanceService:
    """Build the service for one request, so tests can override it."""
    return GrievanceService(session)


GrievanceServiceDep = Annotated[GrievanceService, Depends(get_grievance_service)]

# The first real use of the role guard. Officers and admins may change a status;
# everyone else is authenticated but not allowed.
StaffDep = Annotated[User, Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN))]


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=GrievanceRead,
    summary="File a complaint",
    responses={
        401: {"description": "Missing, invalid or expired token"},
        422: {"description": "Request validation failed"},
    },
)
async def create_grievance(
    payload: GrievanceCreate,
    user: CurrentUserDep,
    service: GrievanceServiceDep,
) -> Grievance:
    """File a complaint as the signed-in user.

    Any authenticated account may file one; an officer is also a resident. The
    reporter is taken from the token and the status is always ``submitted``, so
    neither can be chosen by the client.
    """
    return await service.create(reporter=user, payload=payload)


@router.get(
    "",
    response_model=GrievanceList,
    summary="List your own complaints",
    responses={401: {"description": "Missing, invalid or expired token"}},
)
async def list_my_grievances(
    user: CurrentUserDep,
    service: GrievanceServiceDep,
    limit: Annotated[int, Query(ge=1, le=100, description="Page size")] = 20,
    offset: Annotated[int, Query(ge=0, description="Rows to skip")] = 0,
) -> GrievanceList:
    """Return one page of complaints filed by the caller, newest first.

    The filter is the caller's own id, so this route never returns another
    person's complaint, whatever the query string says.
    """
    items = await service.list_mine(reporter=user, limit=limit, offset=offset)
    return GrievanceList(
        items=[GrievanceRead.model_validate(item) for item in items],
        limit=limit,
        offset=offset,
    )


@router.get(
    "/queue",
    response_model=GrievanceList,
    summary="Officer queue: every complaint, filtered (officer or admin)",
    responses={
        400: {"description": "Unknown status code"},
        401: {"description": "Missing, invalid or expired token"},
        403: {"description": "Signed in, but not an officer or admin"},
    },
)
async def read_grievance_queue(
    _staff: StaffDep,
    service: GrievanceServiceDep,
    status_code: Annotated[
        str | None,
        Query(
            alias="status",
            min_length=1,
            max_length=32,
            description="Only complaints in this status code",
        ),
    ] = None,
    department_id: Annotated[
        uuid.UUID | None,
        Query(description="Only complaints routed to this department"),
    ] = None,
    unassigned: Annotated[
        bool | None,
        Query(description="true: no officer yet; false: an officer has it"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100, description="Page size")] = 20,
    offset: Annotated[int, Query(ge=0, description="Rows to skip")] = 0,
) -> GrievanceList:
    """List complaints for staff, newest first, with optional filters.

    This is why the citizen list keeps its own route: the queue has no reporter
    filter, so it must not be reachable by adding a query parameter to that one.
    Every filter is optional; sending none returns every complaint.
    """
    items = await service.list_queue(
        status_code=status_code,
        department_id=department_id,
        unassigned=unassigned,
        limit=limit,
        offset=offset,
    )
    return GrievanceList(
        items=[GrievanceRead.model_validate(item) for item in items],
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/{grievance_id}/status",
    response_model=GrievanceRead,
    summary="Change a complaint's status (officer or admin)",
    responses={
        400: {"description": "Unknown status code"},
        401: {"description": "Missing, invalid or expired token"},
        403: {"description": "Signed in, but not an officer or admin"},
        404: {"description": "No grievance with that id"},
    },
)
async def update_grievance_status(
    grievance_id: uuid.UUID,
    payload: GrievanceStatusUpdate,
    officer: StaffDep,
    service: GrievanceServiceDep,
) -> Grievance:
    """Move a complaint to another status.

    Restricted to officers and admins by the role guard, which reads the role
    from the database row — a token that claims ``officer`` does not help a
    citizen. Setting the status it already has succeeds without changing
    anything, so a retried request is safe and adds nothing to the timeline.

    The officer is passed down because the change is now attributed: one row is
    appended to the status history, naming who made the decision.
    """
    return await service.update_status(
        grievance_id=grievance_id,
        status_code=payload.status,
        actor=officer,
    )


@router.patch(
    "/{grievance_id}/assignment",
    response_model=GrievanceRead,
    summary="Assign a complaint's department and officer (officer or admin)",
    responses={
        400: {"description": "Unknown or inactive department, or assignee is not staff"},
        401: {"description": "Missing, invalid or expired token"},
        403: {"description": "Signed in, but not an officer or admin"},
        404: {"description": "No grievance with that id"},
    },
)
async def assign_grievance(
    grievance_id: uuid.UUID,
    payload: GrievanceAssignmentUpdate,
    _staff: StaffDep,
    service: GrievanceServiceDep,
) -> Grievance:
    """Set who owns a complaint: its department and its officer.

    Restricted to staff by the role guard. The body states both values, so the
    same call assigns, reassigns and unassigns; ``null`` clears a field. The
    status is not touched — that is a separate decision with its own route.
    """
    return await service.assign(grievance_id=grievance_id, payload=payload)


@router.get(
    "/{grievance_id}/history",
    response_model=GrievanceHistoryList,
    summary="Read a complaint's status history",
    responses={
        401: {"description": "Missing, invalid or expired token"},
        404: {"description": "No grievance with that id, or not visible to the caller"},
    },
)
async def read_grievance_history(
    grievance_id: uuid.UUID,
    user: CurrentUserDep,
    service: GrievanceServiceDep,
) -> GrievanceHistoryList:
    """Return the timeline of a complaint, newest first.

    Any signed-in caller reaches the route; the service decides whether they may
    see this particular complaint. A citizen asking for somebody else's timeline
    gets 404, exactly as if the id did not exist.

    Both statuses are returned as code plus label, so a client renders the words
    an administrator chose without hard-coding them.
    """
    items = await service.list_history(grievance_id=grievance_id, viewer=user)
    return GrievanceHistoryList(
        items=[GrievanceHistoryEntry.model_validate(item) for item in items],
    )
