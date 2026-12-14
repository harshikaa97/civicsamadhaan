"""API tests for the authentication guard and the role guard.

Two layers are tested here:

* ``GET /api/v1/auth/me`` — the first protected route, so the whole path from
  header to user row is exercised.
* ``require_roles`` — the factory has no caller in the API yet, so the tests
  build a throwaway app with one officer-only route. Testing the factory through
  HTTP (rather than calling it directly) is what proves it plugs into FastAPI's
  dependency system and produces our error envelope.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Annotated

import pytest
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.core.security import create_access_token, hash_password
from app.db.session import get_db
from app.modules.users.models import User, UserRole
from app.modules.users.repository import UserRepository

EMAIL = "asha@example.com"
PASSWORD = "correct-horse-battery"


async def register(client: AsyncClient) -> User:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "full_name": "Asha Rao", "password": PASSWORD},
    )
    assert response.status_code == 201
    return User(**response.json())


async def login(client: AsyncClient) -> str:
    response = await client.post(
        "/api/v1/auth/login",
        data={"username": EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


async def make_user(
    session: AsyncSession,
    *,
    role: UserRole = UserRole.CITIZEN,
    is_active: bool = True,
) -> User:
    """Create a user directly, for cases registration cannot produce.

    Registration only ever makes citizens, so an officer has to be inserted as a
    fixture. The row lives inside the test transaction and disappears with it.
    """
    user = await UserRepository(session).create(
        email=EMAIL,
        full_name="Asha Rao",
        hashed_password=hash_password(PASSWORD),
        role=role,
    )
    user.is_active = is_active
    await session.flush()
    return user


def token_for(user: User, *, role: str | None = None, expires_minutes: int = 30) -> str:
    """A token for this user, with optional overrides for the failure tests."""
    return create_access_token(
        subject=str(user.id),
        role=role if role is not None else user.role.value,
        expires_delta=timedelta(minutes=expires_minutes),
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- GET /auth/me -----------------------------------------------------------


async def test_me_returns_the_signed_in_user(client: AsyncClient) -> None:
    await register(client)
    token = await login(client)

    response = await client.get("/api/v1/auth/me", headers=bearer(token))

    assert response.status_code == 200
    body = response.json()
    assert body["email"] == EMAIL
    assert body["role"] == "citizen"
    assert "hashed_password" not in body


async def test_me_without_a_token_returns_401_with_a_challenge(client: AsyncClient) -> None:
    response = await client.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"
    assert response.headers["www-authenticate"] == "Bearer"


async def test_malformed_token_returns_the_same_401_as_a_missing_one(
    client: AsyncClient,
) -> None:
    """No difference in the body: a bad guess must not learn why it failed."""
    missing = await client.get("/api/v1/auth/me")
    malformed = await client.get("/api/v1/auth/me", headers=bearer("not-a-jwt"))

    assert malformed.status_code == 401
    assert malformed.json() == missing.json()
    assert malformed.headers["www-authenticate"] == missing.headers["www-authenticate"]


import base64
async def test_non_bearer_scheme_is_treated_as_no_token(client: AsyncClient) -> None:
    credentials = base64.b64encode(b"test@example.com:dummy").decode()

    response = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Basic {credentials}"},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


async def test_expired_token_returns_401(client: AsyncClient, db_session: AsyncSession) -> None:
    user = await make_user(db_session)

    response = await client.get(
        "/api/v1/auth/me", headers=bearer(token_for(user, expires_minutes=-1))
    )
    no_token = await client.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"
    # "Expired" is not said out loud either.
    assert response.json() == no_token.json()


async def test_token_for_a_user_that_no_longer_exists_returns_401(
    client: AsyncClient,
) -> None:
    """A valid signature is not enough: the row has to exist."""
    token = create_access_token(subject=str(uuid.uuid4()), role="citizen")

    response = await client.get("/api/v1/auth/me", headers=bearer(token))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


async def test_token_of_a_deactivated_user_returns_401(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The token stays valid; the account does not. The guard must follow the row."""
    await register(client)
    token = await login(client)

    user = await UserRepository(db_session).get_by_email(EMAIL)
    assert user is not None
    user.is_active = False
    await db_session.flush()

    response = await client.get("/api/v1/auth/me", headers=bearer(token))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


async def test_me_is_documented_in_openapi(client: AsyncClient) -> None:
    operation = (await client.get("/openapi.json")).json()["paths"]["/api/v1/auth/me"]["get"]

    assert "200" in operation["responses"]
    assert "401" in operation["responses"]


# --- require_roles ----------------------------------------------------------


@pytest.fixture
async def guarded_client(db_session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """A real app plus one officer-only route, using the real guard."""
    # Imported here, not at module level: importing ``app.main`` builds the app,
    # which reads settings, and settings need the test database URL that the
    # session fixtures set up.
    from app.main import create_app

    app = create_app()

    @app.get("/officer-only")
    async def officer_only(
        user: Annotated[User, Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN))],
    ) -> dict[str, str]:
        return {"email": user.email}

    async def _override_get_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client

    app.dependency_overrides.clear()


async def test_role_guard_admits_an_allowed_role(
    guarded_client: AsyncClient, db_session: AsyncSession
) -> None:
    officer = await make_user(db_session, role=UserRole.OFFICER)

    response = await guarded_client.get("/officer-only", headers=bearer(token_for(officer)))

    assert response.status_code == 200
    assert response.json() == {"email": EMAIL}


async def test_role_guard_rejects_the_wrong_role_with_403(
    guarded_client: AsyncClient, db_session: AsyncSession
) -> None:
    citizen = await make_user(db_session, role=UserRole.CITIZEN)

    response = await guarded_client.get("/officer-only", headers=bearer(token_for(citizen)))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


async def test_role_guard_returns_401_before_checking_the_role(
    guarded_client: AsyncClient,
) -> None:
    """Authentication is checked first, so an anonymous caller learns nothing."""
    response = await guarded_client.get("/officer-only")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


async def test_role_guard_ignores_the_role_claim_in_the_token(
    guarded_client: AsyncClient, db_session: AsyncSession
) -> None:
    """A token that says "officer" does not make a citizen an officer.

    The claim records what was true when the token was issued. The row is the
    authority — otherwise a demoted user keeps their old powers until expiry.
    """
    citizen = await make_user(db_session, role=UserRole.CITIZEN)

    response = await guarded_client.get(
        "/officer-only", headers=bearer(token_for(citizen, role="officer"))
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


async def test_role_guard_admits_a_promoted_user_holding_an_old_token(
    guarded_client: AsyncClient, db_session: AsyncSession
) -> None:
    """The same rule in the other direction: a promotion needs no new login."""
    officer = await make_user(db_session, role=UserRole.OFFICER)

    response = await guarded_client.get(
        "/officer-only", headers=bearer(token_for(officer, role="citizen"))
    )

    assert response.status_code == 200


def test_require_roles_with_no_roles_is_rejected() -> None:
    """A guard allowing nobody is a bug, and it fails where the route is defined."""
    with pytest.raises(ValueError):
        require_roles()
