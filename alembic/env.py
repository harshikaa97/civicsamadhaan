"""Alembic environment.

Three things are wired here, and each one prevents a specific mistake:

1. **The database URL comes from Settings**, not from alembic.ini. Migrations
   therefore run against whatever the app would connect to, and no credential
   is ever committed.
2. **``target_metadata`` is the app's ``Base.metadata``**, with every model
   module imported first so its table is registered. A model that is never
   imported is invisible to autogenerate, which silently produces an empty
   migration.
3. **Migrations run on an async engine**, because the app uses asyncpg. Alembic
   itself is sync; ``connection.run_sync`` bridges the two.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.core.config import get_settings
from app.db.base import Base

# Import every module that defines models. This import is for its side effect:
# declaring a model registers it on Base.metadata. Add a line per feature module
# as the project grows (a missing line here = a missing table in autogenerate).
from app.modules.health import models as health_models  # noqa: F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Inject the URL at runtime. "%%" escaping is required because alembic.ini is a
# ConfigParser file, and a literal "%" (common in URL-encoded passwords) would
# otherwise be read as an interpolation token.
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))

target_metadata = Base.metadata


def _configure(**kwargs: object) -> None:
    """Shared context configuration for online and offline runs."""
    context.configure(
        target_metadata=target_metadata,
        # Detect column type changes (VARCHAR(50) -> TEXT). Off by default, and
        # the reason people end up hand-writing those migrations.
        compare_type=True,
        # Detect server_default changes (e.g. adding/removing NOW()).
        compare_server_default=True,
        **kwargs,  # type: ignore[arg-type]
    )


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of executing it (``alembic upgrade --sql``)."""
    _configure(
        url=config.get_main_option("sqlalchemy.url"),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Run migrations on a sync connection (called via run_sync)."""
    _configure(connection=connection)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        # No pool: a migration run is a short-lived one-shot process.
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
