"""API v1 router composition.

This is the one place where the URL tree is assembled. Feature modules expose a
``router``; adding a module here is the whole integration step.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import auth, grievances, health

api_router = APIRouter()

api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(grievances.router)
