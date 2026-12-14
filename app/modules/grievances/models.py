"""Grievance and GrievanceStatus models.

These two live in one module because they are one aggregate: a grievance is
never read without knowing its status, and the status table exists only to
describe grievances. Splitting them would create two modules that always change
together.

``GrievanceStatus`` is a table, not an enum, because the workflow is expected to
change per deployment (a pilot city may add "escalated"), and schema changes
need a migration while rows do not.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.modules.departments.models import Department
    from app.modules.users.models import User


class GrievanceStatus(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One row per state a grievance can be in.

    Seeded by the initial migration with: submitted, under_review, assigned,
    in_progress, resolved, rejected, closed.
    """

    __tablename__ = "grievance_statuses"

    # The stable key application code compares against, e.g. "resolved".
    # Routing and reporting must use this, never the display label.
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)

    # What a citizen sees. Free to change without touching code.
    label: Mapped[str] = mapped_column(String(60), nullable=False)

    description: Mapped[str | None] = mapped_column(Text)

    # Presentation order for status filters and timelines. The database has no
    # opinion on ordering, so it has to be stored explicitly.
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )

    # True for statuses after which nothing more happens (resolved, rejected,
    # closed). Lets "is this complaint still open?" be one boolean instead of an
    # ever-growing NOT IN (...).
    is_terminal: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )

    grievances: Mapped[list[Grievance]] = relationship(
        "Grievance",
        back_populates="status",
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<GrievanceStatus id={self.id} code={self.code!r}>"


class Grievance(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A citizen's complaint.

    Deliberately minimal: this milestone defines the record and its links, not
    the workflow. There is no location, attachment, priority or audit trail yet;
    each of those is a later, additive migration.
    """

    __tablename__ = "grievances"

    __table_args__ = (
        # A complaint with no text is not a complaint. Enforced in the database
        # as well as (later) by Pydantic, because rows also arrive from imports,
        # admin tools and scripts that never touch the API schema.
        CheckConstraint("length(btrim(title)) > 0", name="title_not_blank"),
        # The most common query is "open grievances for department X, newest
        # first". A composite index serves the filter and the ordering in one
        # lookup; the single-column indexes below cover the other lookups.
        Index("ix_grievances_status_id_created_at", "status_id", "created_at"),
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)

    description: Mapped[str] = mapped_column(Text, nullable=False)

    # Every grievance has a status at all times, so RESTRICT: a status that is in
    # use cannot be deleted out from under live records.
    status_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("grievance_statuses.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    # Assigned by triage, so it starts NULL. SET NULL means deleting a
    # department leaves the grievance's history intact rather than blocking the
    # delete or cascading it away.
    department_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL"),
        index=True,
    )

    # Who filed it. RESTRICT, not CASCADE: deleting a citizen must never quietly
    # delete the public record of their complaint. Accounts are deactivated
    # (users.is_active) instead.
    reporter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    # The officer handling it. NULL until assigned; SET NULL if that officer's
    # row is ever removed, so the grievance does not disappear with them.
    assigned_officer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
    )

    status: Mapped[GrievanceStatus] = relationship(
        "GrievanceStatus",
        back_populates="grievances",
    )
    department: Mapped[Department | None] = relationship(
        "Department",
        back_populates="grievances",
    )
    reporter: Mapped[User] = relationship(
        "User",
        back_populates="reported_grievances",
        foreign_keys=[reporter_id],
    )
    assigned_officer: Mapped[User | None] = relationship(
        "User",
        back_populates="assigned_grievances",
        foreign_keys=[assigned_officer_id],
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Grievance id={self.id} title={self.title!r} status_id={self.status_id}>"


__all__ = ["Grievance", "GrievanceStatus"]
