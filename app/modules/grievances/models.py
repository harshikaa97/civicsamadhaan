"""Grievance, GrievanceStatus and GrievanceStatusHistory models.

These live in one module because they are one aggregate: a grievance is never
read without knowing its status, and the status and history tables exist only
to describe grievances. Splitting them would create modules that always change
together.

``GrievanceStatus`` is a table, not an enum, because the workflow is expected to
change per deployment (a pilot city may add "escalated"), and schema changes
need a migration while rows do not.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    false,
    func,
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

    # Oldest first, because that is the order a timeline is read in. The API
    # reverses it for display.
    history: Mapped[list[GrievanceStatusHistory]] = relationship(
        "GrievanceStatusHistory",
        back_populates="grievance",
        order_by="GrievanceStatusHistory.created_at",
        cascade="all, delete-orphan",
        # The database already cascades on delete; this keeps the ORM from
        # loading every history row just to delete a grievance.
        passive_deletes=True,
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Grievance id={self.id} title={self.title!r} status_id={self.status_id}>"


class GrievanceStatusHistory(UUIDPrimaryKeyMixin, Base):
    """One row per status change: the audit trail of a complaint.

    Append-only. A row is written once and never updated, which is why this model
    does **not** use ``TimestampMixin``: an ``updated_at`` column on a record
    that must never change would invite exactly the wrong kind of edit. There is
    only ``created_at``, stamped by the database.

    ``from_status_id`` is nullable on purpose. The first row of every grievance
    has no previous status: it records the act of filing, with ``NULL`` on the
    left and ``submitted`` on the right. A self-referencing "submitted to
    submitted" row would be a lie about what happened.

    ``changed_by_id`` is RESTRICT, like ``grievances.reporter_id``: deleting a
    user must never erase who made a decision. Accounts are deactivated instead.
    """

    __tablename__ = "grievance_status_history"

    __table_args__ = (
        # The timeline query: one grievance, newest first. Same reason as the
        # composite index on grievances — filter and ordering in one lookup.
        Index(
            "ix_grievance_status_history_grievance_id_created_at",
            "grievance_id",
            "created_at",
        ),
    )

    # CASCADE, unlike the other two foreign keys: history has no meaning without
    # its grievance, and a deleted test or seed grievance must not leave orphans.
    grievance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("grievances.id", ondelete="CASCADE"),
        nullable=False,
    )

    # NULL only on the first row, which records the complaint being filed.
    from_status_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("grievance_statuses.id", ondelete="RESTRICT"),
        index=True,
    )

    # RESTRICT: a status that appears in the audit trail cannot be deleted, or
    # the history would lose the words it used.
    to_status_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("grievance_statuses.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    changed_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    # Written by the database, not Python: the time of the decision is a fact
    # about the row, and a wrong application clock must not be able to fake it.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    grievance: Mapped[Grievance] = relationship(
        "Grievance",
        back_populates="history",
    )
    # Both status links point at the same table, so each relationship has to be
    # told which foreign key it follows. Without foreign_keys SQLAlchemy raises
    # AmbiguousForeignKeysError at the first query.
    from_status: Mapped[GrievanceStatus | None] = relationship(
        "GrievanceStatus",
        foreign_keys=[from_status_id],
    )
    to_status: Mapped[GrievanceStatus] = relationship(
        "GrievanceStatus",
        foreign_keys=[to_status_id],
    )
    changed_by: Mapped[User] = relationship(
        "User",
        foreign_keys=[changed_by_id],
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<GrievanceStatusHistory id={self.id} to_status_id={self.to_status_id}>"


__all__ = ["Grievance", "GrievanceStatus", "GrievanceStatusHistory"]
