"""Request and response models for the users module.

These schemas are the API's contract, and the only place where untrusted input
is described. Two rules:

* **A response schema never has a password field.** Not "nulled out", not
  "stripped later" — absent from the class, so there is no code path that can
  accidentally serialise a hash to a client.
* **Unknown fields are rejected** (``extra="forbid"``). A client that posts
  ``{"email": ..., "password": ..., "role": "admin"}`` gets a 422 naming the
  unexpected field, instead of the API silently ignoring it. Silent ignoring is
  how a future refactor turns a harmless field into a privilege escalation.

Validation here is about *shape*: is this an email, is the password long enough.
Whether the email is already taken and whether the password is correct are
business rules and live in the service.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
)

from app.modules.users.models import UserRole

# 12 rather than 8: length is the only password rule that reliably buys security,
# and modern guidance (NIST SP 800-63B) explicitly discourages forcing symbols
# and capital letters — those rules push people towards "Password1!" patterns
# that are both hard to remember and easy to crack.
PASSWORD_MIN_LENGTH = 12

# Argon2 has no 72-byte limit (bcrypt does), but an unbounded password is a CPU
# denial-of-service lever: hashing cost grows with input. 128 is far beyond any
# real passphrase.
PASSWORD_MAX_LENGTH = 128

# A tiny blocklist of the passwords that appear at the top of every breach
# corpus. Twelve characters of "password1234" passes a length check and still
# falls in seconds. A real deployment would use a large list (or a
# Have-I-Been-Pwned lookup); the shape of the check is what matters here.
COMMON_PASSWORDS = frozenset(
    {
        "123456789012",
        "1234567890123",
        "password1234",
        "passwordpassword",
        "qwertyuiop123",
        "qwertyuiopasd",
        "iloveyou1234",
        "welcome12345",
        "adminadmin12",
        "letmein12345",
        "changeme1234",
        "civicsamadhaan",
        "abcd12345678",
    }
)


def _validate_password(value: str) -> str:
    """Length, a blocklist and one shape rule — no composition requirements."""
    if len(value) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"password must be at least {PASSWORD_MIN_LENGTH} characters long")

    if value.isdigit():
        # A 12-digit number is a phone number or a birthday, not a password:
        # roughly a million guesses, and an attacker gets unlimited attempts.
        raise ValueError("password must not be only digits")

    if value.strip().lower() in COMMON_PASSWORDS:
        raise ValueError("password is too common; choose something less predictable")

    return value


# One reusable password type, so the policy cannot drift between registration,
# an admin creating a user, and a future password-reset endpoint.
PasswordStr = Annotated[
    str,
    Field(max_length=PASSWORD_MAX_LENGTH),
    AfterValidator(_validate_password),
]


class UserRegister(BaseModel):
    """Public sign-up payload.

    Note what is *not* here: ``role``. Registration always creates a citizen, and
    that decision is enforced in the service, not by an optional field a client
    could fill in.
    """

    model_config = ConfigDict(extra="forbid")

    # max_length mirrors the database column, so an over-long address fails with
    # a 422 naming the field instead of a 500 from Postgres.
    email: Annotated[EmailStr, Field(max_length=320)]

    full_name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=2, max_length=120),
    ]

    phone: Annotated[str | None, Field(max_length=20)] = None

    # repr=False keeps the password out of logs, tracebacks and error reports.
    password: PasswordStr = Field(repr=False)

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, value: str | None) -> str | None:
        """Light formatting check, not a numbering-plan validator.

        Real E.164 validation needs a library and a country; all this must do is
        guarantee the column holds something that could plausibly be dialled.
        """
        if value is None:
            return None

        cleaned = value.strip()
        if not cleaned:
            return None

        allowed = set("+- ()")
        digits = sum(char.isdigit() for char in cleaned)
        if digits < 7 or not all(char.isdigit() or char in allowed for char in cleaned):
            raise ValueError(
                "phone must contain at least 7 digits and only digits, spaces, "
                "'+', '-' or parentheses"
            )
        return cleaned


class UserRead(BaseModel):
    """A user as the API returns them.

    ``from_attributes=True`` lets FastAPI build this straight from an ORM object.
    ``hashed_password`` is absent by construction — this class is the reason no
    endpoint can leak it.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    phone: str | None
    role: UserRole
    is_active: bool
    created_at: datetime
    updated_at: datetime


class TokenResponse(BaseModel):
    """The OAuth2 token payload.

    Field names are fixed by the OAuth2 spec, not by preference: a client library
    (or Swagger's Authorize button) looks for ``access_token`` and
    ``token_type`` exactly. ``expires_in`` is the conventional hint, in seconds,
    so a client can refresh ahead of a 401 instead of after one.

    Deliberately absent: ``refresh_token``. There is no refresh flow yet, and
    returning a field the server cannot honour is worse than omitting it.
    """

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


__all__ = [
    "COMMON_PASSWORDS",
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "PasswordStr",
    "TokenResponse",
    "UserRead",
    "UserRegister",
]
