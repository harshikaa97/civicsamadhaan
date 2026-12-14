"""Application errors and their HTTP representation.

Why this exists: FastAPI turns unhandled exceptions into an opaque
``Internal Server Error`` and validation failures into its own
``{"detail": [...]}`` shape. Both are fine for a prototype and painful for a
client, which then has to handle two different error formats — plus whatever
each new endpoint invents.

Here we define one error envelope::

    {"error": {"code": "not_found", "message": "Grievance 42 not found."}}

``code`` is stable and machine-readable (clients branch on it); ``message`` is
human-readable and may change. Domain modules add subclasses of ``AppError`` —
they never build JSONResponse by hand, and their services never import FastAPI.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

# Stable, machine-readable codes for the HTTP errors Starlette raises itself.
_HTTP_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    429: "rate_limited",
}


class AppError(Exception):
    """Base class for expected, client-facing failures.

    Raising this from a service keeps the HTTP concern (which status code) in
    the exception class and out of the business logic.
    """

    status_code: int = 500
    code: str = "internal_error"
    default_message: str = "Something went wrong."

    # Optional response headers. A 401 is required to advertise how to
    # authenticate (RFC 9110), and clients and proxies do act on it: without
    # ``WWW-Authenticate: Bearer`` some HTTP clients never retry with a token.
    headers: Mapping[str, str] | None = None

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.default_message
        super().__init__(self.message)


class UnauthenticatedError(AppError):
    """401 — no usable credentials were presented.

    Generalized rather than specific on purpose: a missing header, a malformed
    token, an expired one and a signature that does not verify all get this same
    response. Only the log records which one it was.

    Lives here, not in a module, because every protected route raises it. A
    module-level home would make the second module import the first for no
    reason.
    """

    status_code = 401
    code = "not_authenticated"
    # One message for every cause, including "expired": pointing at the expired
    # token tells an attacker their forged token was structurally fine.
    default_message = "Authentication required. Send a valid bearer token."
    headers = {"WWW-Authenticate": "Bearer"}


class PermissionDeniedError(AppError):
    """403 — the caller is authenticated, but the action is not allowed.

    Distinct from 401 because the client's response differs: retrying with the
    same token will never work, so the app should show "not allowed" rather than
    the login form.
    """

    status_code = 403
    code = "permission_denied"
    default_message = "You do not have permission to perform this action."


def _error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: object | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, object] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(
        status_code=status_code,
        content={"error": body},
        headers=headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach the handlers to an app instance."""

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Without this handler, an unmatched route returns Starlette's
        # {"detail": "Not Found"} while every other error uses our envelope —
        # exactly the inconsistency this module exists to remove. FastAPI's
        # HTTPException subclasses the Starlette one, so this covers both.
        return _error_response(
            status_code=exc.status_code,
            code=_HTTP_CODES.get(exc.status_code, "http_error"),
            message=str(exc.detail),
        )

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        # Expected failure: log at warning, without a stack trace.
        logger.warning(
            "app_error code=%s status=%s path=%s", exc.code, exc.status_code, request.url.path
        )
        return _error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Same envelope as everything else. jsonable_encoder is required because
        # Pydantic's error entries can contain non-JSON values (e.g. ValueError
        # instances inside "ctx").
        logger.info("validation_error path=%s errors=%d", request.url.path, len(exc.errors()))
        return _error_response(
            status_code=422,
            code="validation_error",
            message="Request validation failed.",
            details=jsonable_encoder(exc.errors()),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        # A bug, not a business outcome: log the traceback, tell the client
        # nothing about internals.
        logger.exception("unhandled_error path=%s", request.url.path)
        return _error_response(
            status_code=500,
            code="internal_error",
            message="An unexpected error occurred.",
        )
