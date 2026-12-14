"""User model and the role taxonomy.

No authentication lives here yet: there is no password hashing, no token, no
login endpoint. This milestone only defines the shape of a user row so that
grievances have somebody to point at.

``role`` is a native Postgres enum rather than a lookup table, unlike
``GrievanceStatus``. The distinction is deliberate:

* a **role** is a permission the code branches on (``if user.role is ADMIN``).
  Adding one is a code change anyway, so the enum's rigidity costs nothing and
  buys a database-level guarantee that no row holds a typo like ``"admn"``.
* a **status** is workflow data an administrator may extend (a pilot city wants
  an extra "escalated" step) without a deployment, so it gets a table.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Index,
    Integer,
    String,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.modules.grievances.models import Grievance


class UserRole(StrEnum):
    """Who a user is, which decides what they may do.

    ``StrEnum`` members *are* strings, so a role compares equal to its database
    value and serialises to JSON without a custom encoder.
    """

    CITIZEN = "citizen"
    OFFICER = "officer"
    ADMIN = "admin"


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "users"

    # 320 is the maximum length of an email address per RFC 5321, which is why
    # the column is not VARCHAR(255).
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)

    full_name: Mapped[str] = mapped_column(String(120), nullable=False)

    # Optional, and stored as text: phone numbers are identifiers, not numbers.
    # Leading zeros and country codes matter, so never an integer column.
    phone: Mapped[str | None] = mapped_column(String(20))

    role: Mapped[UserRole] = mapped_column(
        # values_callable stores "citizen" rather than the member name "CITIZEN".
        # Without it Postgres would hold the uppercase name, and every raw query
        # and psql session would disagree with the Python enum's .value.
        Enum(
            UserRole,
            name="user_role",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=UserRole.CITIZEN,
        server_default=UserRole.CITIZEN.value,
    )

    # Nullable on purpose. The auth milestone fills it; until then a user can
    # exist without credentials, and later an OAuth-only account still can.
    hashed_password: Mapped[str | None] = mapped_column(String(255))

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )

    # Two separate relationships to Grievance, because a user appears on that
    # table twice (as reporter and as assigned officer). Each relationship has to
    # be told which foreign key it follows, otherwise SQLAlchemy cannot decide
    # and raises AmbiguousForeignKeysError.
    reported_grievances: Mapped[list[Grievance]] = relationship(
        "Grievance",
        back_populates="reporter",
        foreign_keys="Grievance.reporter_id",
    )
    assigned_grievances: Mapped[list[Grievance]] = relationship(
        "Grievance",
        back_populates="assigned_officer",
        foreign_keys="Grievance.assigned_officer_id",
    )

    @validates("email")
    def _normalise_email(self, key: str, value: str) -> str:
        """Store emails lower-cased and trimmed.

        ``User@Example.com`` and ``user@example.com`` are the same mailbox, but a
        plain UNIQUE constraint sees two different strings. Normalising on the
        way in keeps the unique index meaningful without requiring the CITEXT
        extension.

        Limitation worth knowing: this runs for objects written through the ORM.
        A hand-written INSERT that skips the ORM can still store mixed case, and
        the database will not notice.
        """
        return value.strip().lower()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<User id={self.id} email={self.email!r} role={self.role}>"


class LoginAttempt(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One throttling bucket: failures for an account, or for a client address.

    Not a log of logins. It holds only what the limiter needs: how many failures
    happened in the current window, when that window started, and until when the
    bucket is blocked. Rows are deleted once they are two windows old.

    ``key`` is a SHA-256 digest of the email or address, never the value itself,
    so the table cannot be read as a list of who tried to log in — including the
    many addresses that have no account at all.
    """

    __tablename__ = "login_attempts"
    __table_args__ = (
        # The unique pair is what makes the "create if missing" upsert atomic.
        UniqueConstraint("scope", "key", name="uq_login_attempts_scope"),
        CheckConstraint("scope IN ('email', 'ip')", name="ck_login_attempts_scope"),
        # Supports the cleanup delete of rows from expired windows.
        Index("ix_login_attempts_window_started_at", "window_started_at"),
    )

    scope: Mapped[str] = mapped_column(String(8), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<LoginAttempt scope={self.scope} failures={self.failure_count}>"


__all__ = ["LoginAttempt", "User", "UserRole"]
