"""Authentication endpoints.

Registration only, for now. Login lands in the next checkpoint and shares the
same ``get_user_service`` dependency.

The endpoint itself stays thin on purpose: parse the body, hand it to the
service, return the row. Status codes and the OpenAPI surface belong here;
everything else belongs below.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUserDep
from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.session import get_db
from app.modules.users.models import User
from app.modules.users.schemas import TokenResponse, UserRead, UserRegister
from app.modules.users.service import UserService

router = APIRouter(prefix="/auth", tags=["auth"])


def get_user_service(session: Annotated[AsyncSession, Depends(get_db)]) -> UserService:
    """Build the service for one request.

    A dependency rather than constructing it inside the handler so that tests can
    override it, and so every auth endpoint gets the same per-request session.
    """
    return UserService(session)


UserServiceDep = Annotated[UserService, Depends(get_user_service)]


def _client_ip(request: Request) -> str | None:
    """The address that failed logins are charged to.

    ``request.client`` is the socket's peer. Behind a reverse proxy that is the
    proxy, and every user would share one budget. Reading ``X-Forwarded-For``
    here would be worse: a client can send that header itself and get a fresh
    budget per request. When a proxy is added in front, this function is where the
    fix goes, together with a configured list of trusted proxies.
    """
    return request.client.host if request.client else None


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=UserRead,
    summary="Register a citizen account",
    responses={
        409: {"description": "An account with this email already exists"},
        422: {"description": "Request validation failed"},
    },
)
async def register(payload: UserRegister, service: UserServiceDep) -> User:
    """Create a citizen account.

    Returns 201 with the created user — never the password, never the hash: the
    response model has no field for either.
    """
    return await service.register(payload)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Exchange email and password for a bearer token",
    responses={
        401: {"description": "Incorrect email or password"},
        403: {"description": "Account deactivated"},
        422: {"description": "Request validation failed"},
        429: {"description": "Too many failed attempts for this account or address"},
    },
)
async def login(
    request: Request,
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    service: UserServiceDep,
) -> TokenResponse:
    """Log in with the OAuth2 password flow and receive a JWT.

    The body is ``application/x-www-form-urlencoded`` with ``username`` and
    ``password`` — that is OAuth2's naming, not ours. **Put the email address in
    ``username``**; there is no separate username in this system. Using the
    standard form (rather than JSON) is what makes Swagger's Authorize button
    work, so every protected endpoint can be exercised from ``/docs``.

    A successful login returns only a token. The token carries the user id and
    role; ``GET /auth/me`` reads them back through a dependency rather than
    trusting anything the client sends.

    Repeated failures are limited per account and per client address, and answer
    429 with ``Retry-After``. An unknown email is limited exactly like a real one.
    """
    user = await service.authenticate(
        email=form.username, password=form.password, client_ip=_client_ip(request)
    )

    token = create_access_token(subject=str(user.id), role=user.role.value)

    return TokenResponse(
        access_token=token,
        expires_in=get_settings().access_token_expire_minutes * 60,
    )


@router.get(
    "/me",
    response_model=UserRead,
    summary="Return the signed-in user",
    responses={401: {"description": "Missing, invalid or expired token"}},
)
async def me(user: CurrentUserDep) -> User:
    """Return the account behind the bearer token.

    This is the first protected route, and it exists to prove the guard works
    before anything valuable depends on it. The token alone is not enough: the
    guard loads the user, so a deleted or deactivated account gets 401 here even
    while its token is still signed and unexpired.
    """
    return user
