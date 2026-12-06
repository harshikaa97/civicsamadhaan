"""Declarative base for every ORM model.

This is the only place models import their base class from. Keeping it free of
engine/session code means importing a model never opens a connection — which is
what lets Alembic, tests and type checkers import your models safely.
"""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Explicit names for every constraint SQLAlchemy creates implicitly.
#
# Without this block, Postgres invents names for primary keys, unique indexes and
# foreign keys (``users_pkey``, ``users_email_key``) that SQLAlchemy cannot
# predict. Alembic then generates migrations that are unable to DROP or ALTER
# those constraints later, and the failure shows up months in, on a real
# database. Fixing it costs ten lines now.
#
# %(column_0_label)s resolves to ``table_column``; %(constraint_name)s is the
# name you pass when declaring a named CheckConstraint.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Attaching the convention to the MetaData object is what makes it apply to all
# models that share this Base.
metadata_obj = MetaData(naming_convention=NAMING_CONVENTION)


class Base(DeclarativeBase):
    """Base class for all ORM models."""

    metadata = metadata_obj
