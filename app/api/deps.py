"""Request dependencies that answer two questions: who is calling, may they?

``get_current_user`` turns an ``Authorization: Bearer <token>`` header into a
``User`` row. ``require_roles`` builds a dependency that allows only some roles.

Why these live in ``app/api`` and not in the users module: every module will
protect routes, but none of them should own the *policy of reading a token*.
Keeping it here means a grievances endpoint asks for ``CurrentUserDep`` and gets
a user, without importing security code or repeating the header parsing.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import PermissionDeniedError, UnauthenticatedError
from app.core.security import TokenError, decode_access_token
from app.db.session import get_db
from app.modules.users.models import User, UserRole
from app.modules.users.repository import UserRepository

logger = logging.getLogger(__name__)

# ``auto_error=False`` makes a missing header return ``None`` instead of raising
# FastAPI's own error. That matters: the default error bypasses our envelope and
# has no ``WWW-Authenticate`` header, and we want the missing-token case to be
# indistinguishable from the bad-token case.
#
# ``tokenUrl`` is only used to build the Swagger "Authorize" dialog. It is spelled
# out rather than read from settings because this module is imported at app
# assembly time, and reading settings there would make importing it require a
# configured database. Keep it in step with ``api_v1_prefix``.
oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/api/v1/auth/login",
    auto_error=False,
)


async def get_current_user(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    """Return the user the bearer token belongs to, or raise 401.

    The token is a *claim*, and the database is the truth. So after the signature
    and expiry check, the user is loaded again:

    * a deleted account must stop working immediately, even though its token has
      not expired yet;
    * a deactivated account must be refused, and only the row knows that.

    That is one extra primary-key lookup per authenticated request. It is worth
    it: the alternative is a token that keeps working until it expires, no matter
    what an administrator does to the account.
    """
    if token is None:
        raise UnauthenticatedError()

    try:
        claims = decode_access_token(token)
    except TokenError as exc:
        # The reason (expired, forged, malformed) goes to the log. The client
        # gets one message for all of them, so a failed guess learns nothing.
        logger.info("rejected token: %s", exc)
        raise UnauthenticatedError() from exc

    try:
        user_id = uuid.UUID(claims["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        # A correctly signed token whose subject is not a UUID means this codebase
        # issued it under an older format, or someone else holds the secret.
        logger.warning("rejected token: subject is not a user id")
        raise UnauthenticatedError() from exc

    user = await UserRepository(session).get_by_id(user_id)
    if user is None or not user.is_active:
        # 401 rather than 403 for the inactive case: from the caller's point of
        # view the token is no longer good, and the next step is to log in again —
        # where the login endpoint explains the deactivation with its own 403.
        logger.info("rejected token for user_id=%s: no such active user", user_id)
        raise UnauthenticatedError()

    return user


# The common case as one annotation: ``async def me(user: CurrentUserDep)``.
CurrentUserDep = Annotated[User, Depends(get_current_user)]

RoleGuard = Callable[..., Coroutine[Any, Any, User]]


def require_roles(*roles: UserRole) -> RoleGuard:
    """Build a dependency that admits only the given roles.

    Used as ``Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN))``.

    The role comes from the freshly loaded row, not from the token's ``role``
    claim. Both are present, but only one can be trusted: the claim is whatever
    was true when the token was issued. Reading the row means a demotion takes
    effect on the very next request instead of whenever the token expires.
    """

    allowed = frozenset(roles)

    if not allowed:
        # Almost always a typo, and the failure mode otherwise is a route that
        # silently rejects every user, including admins. Fail loudly at import.
        raise ValueError("require_roles() needs at least one role")

    async def _guard(user: CurrentUserDep) -> User:
        if user.role not in allowed:
            raise PermissionDeniedError()
        return user

    return _guard


__all__ = ["CurrentUserDep", "get_current_user", "oauth2_scheme", "require_roles"]
