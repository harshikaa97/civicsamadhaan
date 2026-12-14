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


__all__ = [
    "GrievanceCreate",
    "GrievanceList",
    "GrievanceRead",
    "GrievanceStatusUpdate",
]
