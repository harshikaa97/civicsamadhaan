"""Application entry point.

``create_app()`` is a factory rather than a module-level app so that tests can
build a fresh instance with different settings and dependency overrides, and so
that importing this module has no side effects beyond constructing one app.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version

from fastapi import FastAPI

from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.db.models import load_all_models
from app.db.session import dispose_engine

logger = logging.getLogger(__name__)


def _package_version() -> str:
    """Read the version from installed metadata so it cannot drift from pyproject."""
    try:
        return version("civicsamadhaan")
    except PackageNotFoundError:  # pragma: no cover - only when running uninstalled
        return "0.0.0"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup and shutdown.

    Deliberately does **not** connect to Postgres here. The engine is created
    lazily on first use, and readiness reports database state; failing the whole
    process because the database was briefly unavailable would turn a short
    outage into a restart loop.

    Shutdown does dispose the pool, so connections are closed cleanly instead of
    being left to the database's timeout.
    """
    settings = get_settings()
    logger.info("starting %s v%s (env=%s)", settings.app_name, _package_version(), settings.env)

    yield

    await dispose_engine()
    logger.info("shutdown complete")


def create_app(settings: Settings | None = None) -> FastAPI:
    # Must happen before the first query: relationships are resolved by class
    # name at mapper-configuration time, so every model module has to be imported
    # or the first SELECT fails with "failed to locate a name".
    load_all_models()

    settings = settings or get_settings()
    configure_logging(settings)

    app = FastAPI(
        title=settings.app_name,
        version=_package_version(),
        debug=settings.debug,
        lifespan=lifespan,
    )

    register_exception_handlers(app)
    app.include_router(api_router, prefix=settings.api_v1_prefix)

    return app


app = create_app()
