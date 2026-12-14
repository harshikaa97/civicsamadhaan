"""API tests for login.

The interesting tests here are not "does a correct password work". They are the
ones about what a *wrong* attempt reveals: the same status, the same body, and
the same amount of work done.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decode_access_token
from app.modules.users import service as user_service_module
from app.modules.users.models import User

EMAIL = "asha@example.com"
PASSWORD = "correct-horse-battery"


async def register(client: AsyncClient, **overrides: object) -> User:
    body: dict[str, object] = {"email": EMAIL, "full_name": "Asha Rao", "password": PASSWORD}
    body.update(overrides)
    response = await client.post("/api/v1/auth/register", json=body)
    assert response.status_code == 201
    return User(**response.json())


async def login(client: AsyncClient, username: str = EMAIL, password: str = PASSWORD):
    return await client.post(
        "/api/v1/auth/login",
        data={"username": username, "password": password},
    )


# --- success ----------------------------------------------------------------


async def test_login_returns_a_usable_token(client: AsyncClient) -> None:
    user = await register(client)

    response = await login(client)

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 1800
    assert body["access_token"]

    claims = decode_access_token(body["access_token"])
    assert claims["sub"] == user.id
    assert claims["role"] == "citizen"


async def test_login_response_contains_no_user_data_beyond_the_token(
    client: AsyncClient,
) -> None:
    await register(client)

    body = (await login(client)).json()

    assert set(body) == {"access_token", "token_type", "expires_in"}


async def test_login_is_case_insensitive_on_email(client: AsyncClient) -> None:
    await register(client)

    # The surrounding spaces are part of the test: a pasted form field carries
    # them just as easily as a JSON field, and the repository normalises both.
    response = await login(client, username="  ASHA@Example.COM ")

    assert response.status_code == 200


async def test_form_field_is_called_username_not_email(client: AsyncClient) -> None:
    """A JSON body is rejected: OAuth2 password flow is form-encoded."""
    await register(client)

    response = await client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})

    assert response.status_code == 422


# --- failure: indistinguishable --------------------------------------------


async def test_wrong_password_returns_401_with_bearer_challenge(
    client: AsyncClient,
) -> None:
    await register(client)

    response = await login(client, password="not-the-right-password")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"
    assert response.headers["www-authenticate"] == "Bearer"


async def test_unknown_email_returns_the_same_response_as_a_wrong_password(
    client: AsyncClient,
) -> None:
    """Byte-identical body, same status, same challenge header.

    Anything that differs here is an oracle: an attacker can register attempts
    against thousands of addresses and learn which ones are real.
    """
    await register(client)

    wrong_password = await login(client, password="not-the-right-password")
    unknown_email = await login(client, username="nobody@example.com")

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()
    assert wrong_password.headers["www-authenticate"] == unknown_email.headers["www-authenticate"]


async def test_unknown_email_still_pays_the_hashing_cost(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dummy verification must actually run.

    Timing cannot be asserted reliably in a test, but the *cause* can: the call
    that burns equivalent CPU time is made on the unknown-email path, and only on
    that path.
    """
    await register(client)
    calls: list[str] = []

    def _record(password: str) -> None:
        calls.append(password)

    monkeypatch.setattr(user_service_module, "verify_dummy_password", _record)

    unknown = await login(client, username="nobody@example.com")
    assert unknown.status_code == 401
    assert calls == ["correct-horse-battery"]

    calls.clear()
    wrong = await login(client, password="not-the-right-password")
    assert wrong.status_code == 401
    # A real user exists, so a real verification ran instead.
    assert calls == []


# --- failure: deactivated account ------------------------------------------


async def test_deactivated_account_returns_403_after_a_correct_password(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await register(client)
    user = await db_session.scalar(select(User).where(User.email == EMAIL))
    assert user is not None
    user.is_active = False
    await db_session.flush()

    response = await login(client)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "account_inactive"


async def test_deactivated_account_with_a_wrong_password_returns_401(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """The account's state must not leak to somebody who cannot log in.

    403 here would confirm both that the address exists and that it was
    deactivated — to anyone who asks.
    """
    await register(client)
    user = await db_session.scalar(select(User).where(User.email == EMAIL))
    assert user is not None
    user.is_active = False
    await db_session.flush()

    response = await login(client, password="not-the-right-password")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


async def test_login_is_documented_in_openapi(client: AsyncClient) -> None:
    response = await client.get("/openapi.json")

    operation = response.json()["paths"]["/api/v1/auth/login"]["post"]
    assert "200" in operation["responses"]
    assert "401" in operation["responses"]
    assert "403" in operation["responses"]
