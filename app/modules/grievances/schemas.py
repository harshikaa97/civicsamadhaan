"""Request and response models for the grievances module.

The rules are the same ones the users module follows:

* **The request schema is the whole input surface.** ``GrievanceCreate`` has a
  title and a description, nothing else. ``extra="forbid"`` means a client that
  sends ``status`` or ``reporter_id`` gets a 422 instead of having the field
  silently ignored — the difference between a rejected request and a field that
  a later refactor might start honouring.
* **The response schema has no internal columns.** No ``status_id``; the client
  gets the stable code and the display label instead.

Validation here is shape only (is the title long enough). Whether the status
code exists and who may change it are business rules and live in the service.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AliasPath, BaseModel, ConfigDict, Field, StringConstraints


class GrievanceCreate(BaseModel):
    """Body of ``POST /grievances``."""

    model_config = ConfigDict(extra="forbid")

    # Short enough to fit a list row, long enough to say something. The database
    # only rejects a blank title; the schema is where the useful minimum lives.
    title: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=3, max_length=200),
    ]

    # A complaint without detail cannot be routed, so ten characters is the
    # floor rather than one. 10000 matches the practical size of a Text column
    # that is typed into a form.
    description: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=10, max_length=10000),
    ]


class GrievanceStatusUpdate(BaseModel):
    """Body of ``PATCH /grievances/{id}/status``.

    One field, on purpose: an officer changes the status and nothing else. They
    cannot edit the citizen's words, and they cannot reassign the complaint —
    each of those is a separate decision with its own rules.
    """

    model_config = ConfigDict(extra="forbid")

    # The stable code, e.g. ``under_review`` — never the display label, which an
    # administrator may rename.
    status: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=32),
    ]


class GrievanceAssignmentUpdate(BaseModel):
    """Body of ``PATCH /grievances/{id}/assignment``.

    Both keys are required and may be ``null``. That makes the body a full
    statement of who owns the complaint and where it belongs: sending it twice
    gives the same result, and there is no "field omitted" case to guess at.
    ``null`` means "no department" or "no officer" — an unassignment.

    Ids only. The display names of the department and the officer are not
    accepted from the client, because the server already knows them.
    """

    model_config = ConfigDict(extra="forbid")

    department_id: uuid.UUID | None
    assigned_officer_id: uuid.UUID | None


class GrievanceRead(BaseModel):
    """A grievance as the API returns it.

    ``status`` and ``status_label`` are read from the loaded relationship with
    ``AliasPath``: the ORM object has ``grievance.status`` (a row), and the API
    contract is two flat strings. Without this the client would receive a nested
    object and every screen would need to know its shape.

    ``from_attributes=True`` lets FastAPI build this straight from the ORM
    object. The repository eager-loads ``status``, so building it here costs no
    extra query and cannot raise ``MissingGreenlet`` in async code.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    description: str
    status: str = Field(validation_alias=AliasPath("status", "code"))
    status_label: str = Field(validation_alias=AliasPath("status", "label"))
    department_id: uuid.UUID | None
    reporter_id: uuid.UUID
    assigned_officer_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class GrievanceList(BaseModel):
    """One page of complaints.

    An object rather than a bare array: it leaves room for ``total`` later and
    echoes the paging that was actually applied, so a client paging with the
    wrong parameters can see what it got.
    """

    items: list[GrievanceRead]
    limit: int
    offset: int


class GrievanceHistoryEntry(BaseModel):
    """One line of a complaint's timeline.

    ``from_status`` is ``None`` on the first entry, which records the complaint
    being filed rather than a change. Both status fields are flat strings built
    with ``AliasPath``, for the same reason as ``GrievanceRead.status``: the ORM
    object holds rows, the client should receive words.

    ``changed_by_name`` is included so a citizen can read "resolved by Meera
    Iyer" without a second request. Only the display name leaves the API — never
    the email or the role of the officer.

    The row has no ``updated_at``: history is append-only.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    from_status: str | None = Field(
        default=None,
        validation_alias=AliasPath("from_status", "code"),
    )
    from_status_label: str | None = Field(
        default=None,
        validation_alias=AliasPath("from_status", "label"),
    )
    to_status: str = Field(validation_alias=AliasPath("to_status", "code"))
    to_status_label: str = Field(validation_alias=AliasPath("to_status", "label"))
    changed_by_id: uuid.UUID
    changed_by_name: str = Field(validation_alias=AliasPath("changed_by", "full_name"))
    created_at: datetime


class GrievanceHistoryList(BaseModel):
    """A complaint's whole timeline, newest first.

    Not paged: a status trail is short by nature, and splitting "who closed it"
    across pages would make the one question this endpoint exists to answer
    awkward. If a workflow ever produces hundreds of entries, this becomes a
    paged response the same way ``GrievanceList`` did.
    """

    items: list[GrievanceHistoryEntry]


__all__ = [
    "GrievanceAssignmentUpdate",
    "GrievanceCreate",
    "GrievanceHistoryEntry",
    "GrievanceHistoryList",
    "GrievanceList",
    "GrievanceRead",
    "GrievanceStatusUpdate",
]
