"""Application errors raised by the grievances module.

Same pattern as the users module: an ``AppError`` subclass carries the status
code and the stable error code, so the service never imports FastAPI and the
router never builds an error response by hand.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from app.core.exceptions import AppError


class GrievanceNotFoundError(AppError):
    """404 — no grievance with that id.

    Also the answer when a citizen asks for somebody else's complaint, once such
    a route exists. 403 would confirm that the id belongs to a real record,
    which is information the caller has no business having.
    """

    status_code = 404
    code = "not_found"
    default_message = "Grievance not found."

    def __init__(self, grievance_id: uuid.UUID) -> None:
        super().__init__(f"Grievance {grievance_id} not found.")
        self.grievance_id = grievance_id


class InvalidStatusError(AppError):
    """400 — the requested status code does not exist.

    400 rather than 422: the valid values are rows in ``grievance_statuses``, so
    Pydantic cannot check them from the request body alone. This is a lookup
    failure, not a malformed request.

    The message lists the valid codes. They are public workflow data — the same
    list a status filter shows — so naming them is helpful, not a leak.
    """

    status_code = 400
    code = "invalid_status"
    default_message = "Unknown status code."

    def __init__(self, status_code: str, valid_codes: Sequence[str]) -> None:
        super().__init__(f"Unknown status {status_code!r}. Valid codes: {', '.join(valid_codes)}.")
        self.invalid_status = status_code


__all__ = ["GrievanceNotFoundError", "InvalidStatusError"]
