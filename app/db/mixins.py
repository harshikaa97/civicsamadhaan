"""Column groups shared by every domain model.

Every table in this project needs the same two things: a UUID primary key and
audit timestamps. Repeating those five lines in each ``models.py`` is how the
copy starts drifting (one table quietly gets a naive ``timestamp``, another uses
an integer id). Declaring them once as mixins gives one definition and one place
to change.

SQLAlchemy's declarative system copies columns from a mixin into the model that
inherits it, so each table still gets its own real ``id`` / ``created_at``
columns — these are not inherited database objects.

A mixin must inherit from nothing (no ``Base``). Inheriting ``Base`` here would
register a table for the mixin itself and produce a spurious ``mixins`` table in
migrations.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column


class UUIDPrimaryKeyMixin:
    """``id UUID PRIMARY KEY`` generated in Python.

    Why UUIDs instead of serial integers:

    * IDs are generated client-side, so a row's identity is known before the
      INSERT reaches the database. That matters once complaints are created
      inside a transaction that may talk to a queue or an external AI service.
    * Sequential integers published in URLs leak how many complaints exist and
      make records trivially enumerable. A UUID is not a security control on its
      own, but it removes that particular foot-gun.
    * Merging data from several environments (a pilot municipal database, an
      import from an existing grievance register) cannot collide.

    The cost is 16 bytes per key and slightly less index locality, which is a
    fine trade for a civic dataset of this size.
    """

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    """``created_at`` / ``updated_at``, both timezone-aware.

    ``server_default=func.now()`` means the *database* stamps the row, so
    inserts issued by migrations, psql or a future worker all get a correct
    time — even if the application clock is wrong.

    ``onupdate=func.now()`` makes SQLAlchemy add ``updated_at = now()`` to every
    UPDATE it emits. It does not fire for raw SQL written by hand; if that ever
    becomes a problem the fix is a database trigger, not more Python.

    ``timezone=True`` is deliberate: a naive timestamp in a civic system means
    "somewhere in the world, at some hour". Everything is stored as UTC instants.
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
