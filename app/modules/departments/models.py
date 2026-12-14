"""Department model.

A department is the *owner* of work: the municipal body a grievance is routed
to once triage decides what it is about (roads, water, sanitation, ...).

It is a table rather than an enum because departments are operational data:
a city adds, renames and deactivates them without shipping code. Enums are for
taxonomies that the application itself branches on; departments are rows an
administrator edits.

This module contains the model and nothing else — no imports from routers,
services or repositories, so Alembic and tests can import it cheaply.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, String, Text, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    # Imported for type checkers only. At runtime the relationship below refers
    # to the class by string name, so users/departments/grievances can import
    # each other in any order without a circular import.
    from app.modules.grievances.models import Grievance


class Department(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "departments"

    # Human-readable name, e.g. "Public Works Department".
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)

    # Short, stable, machine-friendly handle, e.g. "PWD" or "water-supply".
    # Integrations and routing rules should key off this, never off the display
    # name: renaming "PWD" to "Public Works" must not silently break routing.
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)

    description: Mapped[str | None] = mapped_column(Text)
    contact_email: Mapped[str | None] = mapped_column(String(320))

    # Departments are retired, not deleted: a resolved grievance must still be
    # able to point at the department that handled it. Filter lists on this
    # rather than removing rows.
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )

    # One department owns many grievances; the inverse side is Grievance.department.
    grievances: Mapped[list[Grievance]] = relationship(
        "Grievance",
        back_populates="department",
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Department id={self.id} code={self.code!r}>"
