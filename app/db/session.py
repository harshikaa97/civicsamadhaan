"""Async engine, session factory and the request-scoped session dependency.

The engine owns the connection pool and must exist once per process, not once
per request. ``get_engine()`` is therefore cached, in the same spirit as
``get_settings()``: cheap to call, expensive to build.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    """Build the process-wide engine (and its connection pool)."""
    settings = get_settings()
    return create_async_engine(
        settings.database_url,
        # echo=SQL logging. Tied to DEBUG so it is on in dev and off in prod.
        echo=settings.debug,
        # Cheap liveness check before handing out a pooled connection. Without
        # it, the first request after Postgres restarts fails with a confusing
        # "connection was closed" error.
        pool_pre_ping=True,
        # Discard connections older than 30 minutes, so the database's own
        # idle-connection reaper never hands you a dead socket.
        pool_recycle=1800,
    )


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """Build the session factory bound to the engine."""
    return async_sessionmaker(
        bind=get_engine(),
        # Expire objects after commit? In async code the answer must be no:
        # an expired attribute triggers a lazy refresh on next access, which
        # raises MissingGreenlet outside the greenlet that ran the query.
        expire_on_commit=False,
    )


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, always closed.

    Transaction policy: **services own the commit**. This dependency does not
    commit, because a request may touch several repositories and only the
    use case knows when the work is complete. Leaving the block uncommitted
    rolls back automatically when the session closes.
    """
    async with get_sessionmaker()() as session:
        yield session


async def ping() -> bool:
    """Return True if the database answers ``SELECT 1``.

    Used by the readiness probe and by local smoke checks. Deliberately opens
    its own short-lived session so it can be called without a request.
    """
    try:
        async with get_sessionmaker()() as session:
            await session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - readiness must report, never raise
        return False
    return True


async def dispose_engine() -> None:
    """Close the pool and clear the caches. Called from the app lifespan."""
    if get_engine.cache_info().currsize:
        await get_engine().dispose()
    get_sessionmaker.cache_clear()
    get_engine.cache_clear()
