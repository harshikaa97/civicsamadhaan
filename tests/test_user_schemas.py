"""Tests for the user request/response schemas.

Pure Pydantic: no database, no app. These define the API contract, so each test
names one rule a client could otherwise get wrong.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.modules.users.models import User, UserRole
from app.modules.users.schemas import (
    PASSWORD_MIN_LENGTH,
    UserRead,
    UserRegister,
)


def valid_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "email": "asha@example.com",
        "full_name": "Asha Rao",
        "password": "correct-horse-battery",
    }
    payload.update(overrides)
    return payload


# --- accepted input ---------------------------------------------------------


def test_valid_registration_is_accepted() -> None:
    payload = UserRegister(**valid_payload())

    assert payload.email == "asha@example.com"
    assert payload.phone is None


def test_password_is_not_in_repr() -> None:
    """A password in a repr ends up in a log the first time something raises."""
    payload = UserRegister(**valid_payload(password="a-very-secret-passphrase"))

    assert "a-very-secret-passphrase" not in repr(payload)


def test_email_domain_is_normalised() -> None:
    payload = UserRegister(**valid_payload(email="Asha@Example.COM"))

    # EmailStr lower-cases the domain; the local part keeps its case here and is
    # lower-cased by the User model's validator when the row is written.
    assert payload.email == "Asha@example.com"


def test_full_name_is_trimmed() -> None:
    payload = UserRegister(**valid_payload(full_name="  Asha Rao  "))

    assert payload.full_name == "Asha Rao"


@pytest.mark.parametrize("phone", [None, "", "   "])
def test_blank_phone_becomes_none(phone: str | None) -> None:
    assert UserRegister(**valid_payload(phone=phone)).phone is None


def test_formatted_phone_is_accepted() -> None:
    payload = UserRegister(**valid_payload(phone="+91 98765 43210"))

    assert payload.phone == "+91 98765 43210"


# --- password policy --------------------------------------------------------


def test_password_at_the_minimum_length_is_accepted() -> None:
    password = "a" * PASSWORD_MIN_LENGTH
    assert UserRegister(**valid_payload(password=password)).password == password


def test_short_password_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        UserRegister(**valid_payload(password="a" * (PASSWORD_MIN_LENGTH - 1)))

    assert "at least" in str(exc_info.value)


def test_over_long_password_is_rejected() -> None:
    """Bounded so an enormous body cannot tie up the hashing CPU."""
    with pytest.raises(ValidationError):
        UserRegister(**valid_payload(password="a" * 129))


def test_all_digit_password_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        UserRegister(**valid_payload(password="987654321012"))

    assert "only digits" in str(exc_info.value)


def test_common_password_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        UserRegister(**valid_payload(password="password1234"))

    assert "too common" in str(exc_info.value)


def test_common_password_check_ignores_case_and_padding() -> None:
    with pytest.raises(ValidationError):
        UserRegister(**valid_payload(password="  Password1234  "))


# --- rejected input ---------------------------------------------------------


@pytest.mark.parametrize("email", ["not-an-email", "missing@domain", "@example.com", ""])
def test_invalid_email_is_rejected(email: str) -> None:
    with pytest.raises(ValidationError):
        UserRegister(**valid_payload(email=email))


def test_over_long_email_is_rejected() -> None:
    long_address = f"{'a' * 310}@example.com"

    with pytest.raises(ValidationError):
        UserRegister(**valid_payload(email=long_address))


@pytest.mark.parametrize("name", ["A", "  A  ", ""])
def test_full_name_needs_at_least_two_characters(name: str) -> None:
    with pytest.raises(ValidationError):
        UserRegister(**valid_payload(full_name=name))


@pytest.mark.parametrize("phone", ["abc", "12345", "1234567x", "+91 98765 43210 ext 4"])
def test_invalid_phone_is_rejected(phone: str) -> None:
    with pytest.raises(ValidationError):
        UserRegister(**valid_payload(phone=phone))


def test_unknown_fields_are_rejected() -> None:
    """The privilege-escalation guard: a client cannot smuggle in a role.

    With the default ``extra="ignore"`` this payload would succeed and quietly
    drop the role, which is exactly the behaviour that lulls a team into
    believing the field is handled.
    """
    with pytest.raises(ValidationError) as exc_info:
        UserRegister(**valid_payload(role="admin"))

    assert "role" in str(exc_info.value)


# --- response shape ---------------------------------------------------------


def test_user_read_has_no_password_field() -> None:
    assert "hashed_password" not in UserRead.model_fields
    assert "password" not in UserRead.model_fields


def test_user_read_builds_from_an_orm_user_and_drops_the_hash() -> None:
    now = datetime.now(UTC)
    user = User(
        id=uuid.uuid4(),
        email="asha@example.com",
        full_name="Asha Rao",
        hashed_password="$argon2id$v=19$m=65536,t=3,p=4$fake",
        role=UserRole.CITIZEN,
        is_active=True,
        created_at=now,
        updated_at=now,
    )

    dumped = UserRead.model_validate(user).model_dump()

    assert "hashed_password" not in dumped
    assert "$argon2id$" not in str(dumped)
    assert dumped["email"] == "asha@example.com"
    assert dumped["role"] is UserRole.CITIZEN
