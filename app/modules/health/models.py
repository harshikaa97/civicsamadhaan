"""Throwaway model: proof that the ORM, migrations and naming conventions work.

``health_checks`` holds one timestamped row per manual DB smoke check. It is not
part of the civic domain and can be dropped once real tables exist (dropping it
is itself a migration, which is the point — this table exercises the whole path
from model to Alembic to Postgres and back).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class HealthCheck(Base):
    __tablename__ = "health_checks"

    id: Mapped[int] = mapped_column(primary_key=True)

    # timezone=True is not optional: a naive timestamp in a civic system means
    # "somewhere in the world, at some hour". Always store aware UTC.
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    note: Mapped[str | None] = mapped_column(String(200))

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<HealthCheck id={self.id} checked_at={self.checked_at!r}>"
