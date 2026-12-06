"""Health and readiness probes.

Two endpoints instead of one, because they answer different questions and are
consumed by different things:

* ``/health/live`` — "is the process running?" It touches nothing, so it can
  only fail if the event loop is dead. A container orchestrator restarts the
  container when this fails.
* ``/health/ready`` — "can it serve traffic right now?" It checks the database,
  so a brief Postgres blip removes the instance from the load balancer without
  restarting it.

Collapsing them into a single endpoint is how a two-second database hiccup turns
into a restart loop.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.db.session import ping

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live", summary="Liveness probe")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get(
    "/ready",
    summary="Readiness probe",
    responses={
        200: {"description": "Ready to serve traffic"},
        503: {"description": "A dependency is unreachable"},
    },
)
async def ready() -> JSONResponse:
    payload: dict[str, Any] = {"status": "ok", "database": "ok"}

    if not await ping():
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "database": "unreachable"},
        )

    return JSONResponse(status_code=200, content=payload)
