"""Tests for the ``create_user`` command.

The interesting parts are not that a row is written. They are that the role is
honoured, that the password is hashed and never printed, and that bad input stops
before anything reaches the database.
"""

from __future__ import annotations

import getpass

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import verify_password
from app.modules.users.models import User, UserRole
from app.scripts.create_user import CliError, build_parser, create_user, main

EMAIL = "officer@city.gov"
PASSWORD = "correct-horse-battery"


async def run_create(session: AsyncSession, **overrides: object) -> User:
    arguments: dict[str, object] = {
        "email": EMAIL,
        "full_name": "Ravi Kumar",
        "password": PASSWORD,
        "role": UserRole.OFFICER,
    }
    arguments.update(overrides)
    return await create_user(session, **arguments)  # type: ignore[arg-type]


# --- the happy paths --------------------------------------------------------


async def test_creates_an_officer(db_session: AsyncSession) -> None:
    user = await run_create(db_session)

    assert user.role is UserRole.OFFICER
    assert user.email == EMAIL
    assert user.full_name == "Ravi Kumar"
    assert user.is_active is True


async def test_creates_an_admin(db_session: AsyncSession) -> None:
    user = await run_create(db_session, role=UserRole.ADMIN, email="admin@city.gov")

    assert user.role is UserRole.ADMIN


async def test_password_is_hashed_and_usable(db_session: AsyncSession) -> None:
    user = await run_create(db_session)

    assert user.hashed_password is not None
    assert user.hashed_password.startswith("$argon2id$")
    assert PASSWORD not in user.hashed_password
    assert verify_password(PASSWORD, user.hashed_password) is True


async def test_email_is_normalised(db_session: AsyncSession) -> None:
    user = await run_create(db_session, email="  Officer@City.GOV ")

    assert user.email == "officer@city.gov"


# --- what must not happen ---------------------------------------------------


async def test_duplicate_email_is_refused_before_inserting(db_session: AsyncSession) -> None:
    await run_create(db_session)

    with pytest.raises(CliError, match="already exists"):
        await run_create(db_session)


async def test_weak_password_is_rejected_before_touching_the_database(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(ValidationError):
        await run_create(db_session, password="short")

    assert await db_session.scalar(select(User).where(User.email == EMAIL)) is None


async def test_invalid_email_is_rejected(db_session: AsyncSession) -> None:
    with pytest.raises(ValidationError):
        await run_create(db_session, email="not-an-email")


# --- the command line itself ------------------------------------------------


def test_documented_command_line_parses() -> None:
    args = build_parser().parse_args(
        ["--email", EMAIL, "--full-name", "Ravi Kumar", "--role", "officer"]
    )

    assert (args.email, args.full_name, args.role) == (EMAIL, "Ravi Kumar", "officer")
    assert args.phone is None


def test_missing_arguments_fail_with_argparse_usage() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args([])


def test_unknown_role_is_refused() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            ["--email", EMAIL, "--full-name", "Ravi Kumar", "--role", "superuser"]
        )


def test_main_reports_a_bad_password_without_creating_anything(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], migrated_database: str
) -> None:
    """Exit code 2 for invalid input; the message names the field, not the value."""
    answers = iter(["short", "short"])
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(answers))

    code = main(["--email", EMAIL, "--full-name", "Ravi Kumar", "--role", "officer"])

    captured = capsys.readouterr()
    assert code == 2
    assert "password" in captured.err
    assert "short" not in captured.err + captured.out


def test_main_reports_mismatched_passwords(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter([PASSWORD, "different-password"])
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(answers))

    code = main(["--email", EMAIL, "--full-name", "Ravi Kumar", "--role", "officer"])

    assert code == 1
    assert "do not match" in capsys.readouterr().err
