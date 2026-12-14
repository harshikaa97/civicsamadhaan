"""API tests for registration.

These go through the real app, the real service and a real Postgres — the whole
path a client takes — so they catch wiring mistakes that unit tests cannot.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import verify_password
from app.modules.users.models import User, UserRole
from app.modules.users.repository import UserRepository


def registration_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "email": "asha@example.com",
        "full_name": "Asha Rao",
        "password": "correct-horse-battery",
    }
    body.update(overrides)
    return body


async def test_register_returns_201_with_the_user(client: AsyncClient) -> None:
    response = await client.post("/api/v1/auth/register", json=registration_body())

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "asha@example.com"
    assert body["full_name"] == "Asha Rao"
    assert body["role"] == "citizen"
    assert body["is_active"] is True
    assert body["id"]
    assert body["created_at"] and body["updated_at"]


async def test_register_never_returns_credentials(client: AsyncClient) -> None:
    response = await client.post("/api/v1/auth/register", json=registration_body())

    body = response.json()
    assert "password" not in body
    assert "hashed_password" not in body
    assert "argon2" not in response.text


async def test_register_stores_a_hash_not_the_password(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await client.post("/api/v1/auth/register", json=registration_body())

    user = await db_session.scalar(select(User).where(User.email == "asha@example.com"))

    assert user is not None
    assert user.hashed_password is not None
    assert user.hashed_password.startswith("$argon2id$")
    assert "correct-horse-battery" not in user.hashed_password
    # The hash is a real one: the original password verifies against it.
    assert verify_password("correct-horse-battery", user.hashed_password)


async def test_registered_user_is_a_citizen_in_the_database(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await client.post("/api/v1/auth/register", json=registration_body())

    user = await db_session.scalar(select(User).where(User.email == "asha@example.com"))

    assert user is not None
    assert user.role is UserRole.CITIZEN
    assert user.is_active is True


async def test_duplicate_email_returns_409_with_the_error_envelope(
    client: AsyncClient,
) -> None:
    await client.post("/api/v1/auth/register", json=registration_body())

    response = await client.post("/api/v1/auth/register", json=registration_body())

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "email_already_registered"
    assert "already exists" in error["message"]


async def test_duplicate_check_ignores_email_case(client: AsyncClient) -> None:
    await client.post("/api/v1/auth/register", json=registration_body())

    response = await client.post(
        "/api/v1/auth/register", json=registration_body(email="ASHA@Example.COM")
    )

    assert response.status_code == 409


async def test_registration_race_still_returns_409(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulates two requests passing the advisory check at the same time.

    With ``exists_with_email`` always answering "no", the second INSERT is what
    fails. The API must still answer 409 — not 500 — which is what the
    IntegrityError branch in the service is for.
    """

    async def _never_exists(self: UserRepository, email: str) -> bool:
        return False

    monkeypatch.setattr(UserRepository, "exists_with_email", _never_exists)

    first = await client.post("/api/v1/auth/register", json=registration_body())
    second = await client.post("/api/v1/auth/register", json=registration_body())

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "email_already_registered"


async def test_client_cannot_choose_a_role(client: AsyncClient) -> None:
    """``role`` is not in the schema, and unknown fields are rejected outright."""
    response = await client.post("/api/v1/auth/register", json=registration_body(role="admin"))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_weak_password_returns_422(client: AsyncClient) -> None:
    response = await client.post("/api/v1/auth/register", json=registration_body(password="short"))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_invalid_email_returns_422(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register", json=registration_body(email="not-an-email")
    )

    assert response.status_code == 422


async def test_email_and_name_are_normalised_end_to_end(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json=registration_body(email="Asha@Example.COM", full_name="  Asha Rao  "),
    )

    user = await db_session.scalar(select(User).where(User.email == "asha@example.com"))

    assert user is not None
    assert user.full_name == "Asha Rao"


async def test_registration_is_documented_in_openapi(client: AsyncClient) -> None:
    response = await client.get("/openapi.json")

    assert response.status_code == 200
    operation = response.json()["paths"]["/api/v1/auth/register"]["post"]
    assert "201" in operation["responses"]
    assert "409" in operation["responses"]
