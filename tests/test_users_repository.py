"""Tests for UserRepository against a real PostgreSQL.

The repository is thin on purpose, so these tests are about the two things that
actually can go wrong: email matching (case and whitespace) and whether the
database constraint — not application code — is what rejects a duplicate.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.users.models import UserRole
from app.modules.users.repository import UserRepository

# A stand-in for a real Argon2 hash. The repository treats it as opaque text;
# hashing itself is covered by tests/test_security.py.
HASH = "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$c29tZS1oYXNo"


@pytest.fixture
def repo(db_session: AsyncSession) -> UserRepository:
    return UserRepository(db_session)


async def test_create_persists_a_user_with_defaults(repo: UserRepository) -> None:
    user = await repo.create(
        email="asha@example.com",
        full_name="Asha Rao",
        hashed_password=HASH,
    )

    assert isinstance(user.id, uuid.UUID)
    assert user.email == "asha@example.com"
    assert user.role is UserRole.CITIZEN
    assert user.is_active is True
    # server defaults came back from the database, not from Python
    assert user.created_at is not None
    assert user.updated_at is not None


async def test_create_normalises_the_email(repo: UserRepository) -> None:
    user = await repo.create(
        email="  Asha@Example.COM ",
        full_name="Asha Rao",
        hashed_password=HASH,
    )

    assert user.email == "asha@example.com"


async def test_create_stores_the_given_role(repo: UserRepository) -> None:
    user = await repo.create(
        email="officer@example.com",
        full_name="Officer Rao",
        hashed_password=HASH,
        role=UserRole.OFFICER,
    )

    assert user.role is UserRole.OFFICER


async def test_get_by_email_ignores_case_and_whitespace(repo: UserRepository) -> None:
    created = await repo.create(
        email="asha@example.com",
        full_name="Asha Rao",
        hashed_password=HASH,
    )

    found = await repo.get_by_email("  ASHA@EXAMPLE.COM  ")

    assert found is not None
    assert found.id == created.id


async def test_get_by_email_returns_none_when_unknown(repo: UserRepository) -> None:
    assert await repo.get_by_email("nobody@example.com") is None


async def test_get_by_id_returns_the_user(repo: UserRepository) -> None:
    created = await repo.create(
        email="asha@example.com",
        full_name="Asha Rao",
        hashed_password=HASH,
    )

    found = await repo.get_by_id(created.id)

    assert found is not None
    assert found.email == "asha@example.com"


async def test_get_by_id_returns_none_for_a_random_id(repo: UserRepository) -> None:
    assert await repo.get_by_id(uuid.uuid4()) is None


async def test_exists_with_email(repo: UserRepository) -> None:
    await repo.create(email="asha@example.com", full_name="Asha Rao", hashed_password=HASH)

    assert await repo.exists_with_email("asha@example.com") is True
    assert await repo.exists_with_email("ASHA@example.com") is True
    assert await repo.exists_with_email("other@example.com") is False


async def test_duplicate_email_is_rejected_by_the_database(
    repo: UserRepository,
) -> None:
    """No application check stands between the two inserts.

    The unique constraint must be what stops the second row: a service-level
    check alone can always be lost to two concurrent registrations.
    """
    await repo.create(email="asha@example.com", full_name="Asha Rao", hashed_password=HASH)

    with pytest.raises(IntegrityError):
        async with repo._session.begin_nested():  # noqa: SLF001 - a savepoint keeps the test transaction usable
            await repo.create(
                email="ASHA@example.com",
                full_name="Asha Again",
                hashed_password=HASH,
            )


async def test_create_flushes_without_committing(
    repo: UserRepository, db_session: AsyncSession
) -> None:
    """The INSERT is sent, but the transaction is still open.

    That is the whole point of "services own the commit": the row is usable
    inside the request (constraints checked, defaults populated) while the
    caller still gets to roll everything back if a later step fails.
    """
    await repo.create(email="asha@example.com", full_name="Asha Rao", hashed_password=HASH)

    count = await db_session.scalar(
        text("SELECT count(*) FROM users WHERE email = 'asha@example.com'")
    )
    assert count == 1

    assert db_session.in_transaction() is True
    assert db_session.get_transaction() is not None
