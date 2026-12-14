"""Create a user from the command line, including staff accounts.

Why this exists: ``POST /api/v1/auth/register`` only ever creates citizens, and
that is deliberate — nobody should be able to grant themselves officer powers
over HTTP. But the first officer has to come from somewhere, so account creation
with a chosen role is a shell command: it needs access to the server, which is
already the strongest permission there is.

Run it::

    python -m app.scripts.create_user \\
        --email officer@city.gov --full-name "Ravi Kumar" --role officer

The password is typed at a prompt, never passed as an argument: arguments end up
in shell history and in ``ps`` output. Input validation is the *same* code
registration uses (``UserRegister``), so a password the API would reject is
rejected here too.

This module imports no FastAPI and does not start the app. It opens a database
session, writes one row, commits, and exits.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from collections.abc import Sequence

from anyio import to_thread
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.db.models import load_all_models
from app.db.session import get_sessionmaker
from app.modules.users.models import User, UserRole
from app.modules.users.repository import UserRepository
from app.modules.users.schemas import UserRegister

# This module is an entry point, like ``app.main`` and ``alembic/env.py``, so it
# has the same obligation: make every mapper known before the first query. Without
# this, ``users`` -> ``Grievance`` resolves to a class nobody imported and the first
# SELECT dies with "failed to locate a name". The test suite could not see that,
# because it imports every model somewhere; running the command did.
load_all_models()


class CliError(Exception):
    """A failure the operator can act on, such as a duplicate email.

    Separate from ``ValidationError`` (bad input) because the exit codes differ
    and a script calling this command can tell the two apart.
    """


async def create_user(
    session: AsyncSession,
    *,
    email: str,
    full_name: str,
    password: str,
    role: UserRole,
    phone: str | None = None,
) -> User:
    """Insert one user with the given role. Flushes, does not commit.

    Taking the session as an argument is what makes this testable: the test hands
    in the transaction it rolls back, and ``main`` hands in a real one.
    """
    # The same schema the endpoint uses, so email, name, phone and password rules
    # cannot drift between the API and the CLI. Only the role is added here.
    payload = UserRegister(email=email, full_name=full_name, phone=phone, password=password)

    users = UserRepository(session)

    if await users.exists_with_email(str(payload.email)):
        raise CliError(f"an account with {payload.email} already exists")

    try:
        user = await users.create(
            email=str(payload.email),
            full_name=payload.full_name,
            phone=payload.phone,
            # Argon2 is CPU-bound; running it off the loop keeps this honest even
            # though the process is a one-shot command.
            hashed_password=await to_thread.run_sync(hash_password, payload.password),
            role=role,
        )
    except IntegrityError as exc:
        # Two shells running this at once: the unique constraint decides.
        raise CliError(f"an account with {payload.email} already exists") from exc

    return user


def _prompt_password() -> str:
    """Ask twice, so a typo does not create an account nobody can log into."""
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Repeat password: "):
        raise CliError("the two passwords do not match")
    return password


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.scripts.create_user",
        description="Create a user account, including officer and admin accounts.",
    )
    parser.add_argument("--email", required=True, help="login address")
    parser.add_argument("--full-name", required=True, dest="full_name", help="display name")
    parser.add_argument(
        "--role",
        required=True,
        choices=[role.value for role in UserRole],
        help="permission level; registration only creates citizens",
    )
    parser.add_argument("--phone", default=None, help="optional phone number")
    return parser


async def _run(args: argparse.Namespace, password: str) -> User:
    async with get_sessionmaker()() as session:
        user = await create_user(
            session,
            email=args.email,
            full_name=args.full_name,
            password=password,
            role=UserRole(args.role),
            phone=args.phone,
        )
        # The script owns the transaction, exactly as the service does in a request.
        await session.commit()
        return user


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point. Returns a process exit code; it never raises for bad input."""
    args = build_parser().parse_args(argv)

    try:
        user = asyncio.run(_run(args, _prompt_password()))
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValidationError as exc:
        for error in exc.errors():
            field = ".".join(str(part) for part in error["loc"])
            print(f"error: {field}: {error['msg']}", file=sys.stderr)
        return 2

    # The role and the id are safe to print. The password and its hash never are.
    print(f"created {user.role.value} account: {user.email} (id={user.id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
