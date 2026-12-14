"""User business logic.

The service is where policy lives: who may be created, whether a password is
hashed, when a transaction is committed. It talks to the repository and to
``app.core.security`` — never to FastAPI, so it can be called from a test, a CLI
script or a worker job without an HTTP request.
"""

from __future__ import annotations

from anyio import to_thread
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password, verify_dummy_password, verify_password
from app.modules.users.errors import (
    EmailAlreadyRegisteredError,
    InactiveAccountError,
    InvalidCredentialsError,
)
from app.modules.users.models import User, UserRole
from app.modules.users.repository import UserRepository
from app.modules.users.schemas import UserRegister
from app.modules.users.throttle import LoginThrottle


class UserService:
    """Use cases that operate on users."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._users = UserRepository(session)
        self._throttle = LoginThrottle(session)

    async def register(self, payload: UserRegister) -> User:
        """Create a citizen account and commit it.

        Three things here are deliberate:

        * **The role is decided here**, not taken from the payload. ``UserRegister``
          has no role field at all, so a client cannot ask for one; the service
          passes ``CITIZEN`` explicitly so the decision is visible at the place
          that makes it rather than buried in a model default.
        * **Hashing runs in a worker thread.** Argon2 is CPU-bound by design (~50
          to 100 ms). Called directly in this coroutine it would block the event
          loop, so every other request on the worker waits. ``to_thread`` moves it
          off the loop; ``anyio`` is already a Starlette dependency.
        * **The duplicate check is advisory, not authoritative.** It exists to
          produce a clean 409 without attempting an insert that must fail. Two
          requests can both pass it, so the ``IntegrityError`` branch catches the
          loser and reports the same 409. Without that branch a race would surface
          as a 500.
        """
        if await self._users.exists_with_email(str(payload.email)):
            raise EmailAlreadyRegisteredError()

        hashed_password = await to_thread.run_sync(hash_password, payload.password)

        try:
            # A savepoint, not a bare try: once an INSERT raises inside a Postgres
            # transaction, that transaction is aborted and every later statement
            # fails with "current transaction is aborted". Rolling back to a
            # savepoint discards only the failed INSERT and leaves the surrounding
            # transaction usable — which is what lets the caller commit or carry on
            # after an expected conflict.
            async with self._session.begin_nested():
                user = await self._users.create(
                    email=str(payload.email),
                    full_name=payload.full_name,
                    phone=payload.phone,
                    hashed_password=hashed_password,
                    role=UserRole.CITIZEN,
                )
        except IntegrityError as exc:
            raise EmailAlreadyRegisteredError() from exc

        # Services own the commit — the repository only flushed.
        await self._session.commit()
        return user

    async def authenticate(
        self, *, email: str, password: str, client_ip: str | None = None
    ) -> User:
        """Check credentials and return the user, or raise.

        Before anything else, the rate limit runs (see ``throttle.py``): five
        failures per account and twenty per client address in a 15-minute window,
        then 429 until the window ends. It sits first because a blocked attempt
        should not spend Argon2's CPU, and because the bucket is keyed by the
        submitted email, so a 429 reveals nothing about whether that account
        exists.

        The three checks below are ordered, and the order is the security property:

        1. **No such user** — verify the password against a throwaway hash, then
           fail. Without that, an unknown email would return in ~1 ms while a
           wrong password takes ~60 ms, and timing alone would reveal which
           addresses have accounts. This is the timing-parity rule: the two
           failure paths must cost the same and say the same thing.
        2. **Wrong password** — the same error, the same cost.
        3. **Deactivated account** — checked only after the password is proven
           correct. Saying "this account is deactivated" to someone who does not
           know the password would leak the account's existence and state.

        Both hashing calls go through ``to_thread``: Argon2 is CPU-bound, and
        blocking the event loop for every login attempt is a trivial way to take
        the whole API down.
        """
        await self._throttle.check(email=email, client_ip=client_ip)

        user = await self._users.get_by_email(email)

        if user is None or user.hashed_password is None:
            # Burn equivalent CPU time, then fail exactly like a wrong password.
            await to_thread.run_sync(verify_dummy_password, password)
            # Count the failure for both budgets. Only a failure is recorded: a
            # correct password below clears the account's counter instead.
            await self._throttle.record_failure(email=email, client_ip=client_ip)
            raise InvalidCredentialsError()

        password_matches = await to_thread.run_sync(verify_password, password, user.hashed_password)
        if not password_matches:
            await self._throttle.record_failure(email=email, client_ip=client_ip)
            raise InvalidCredentialsError()

        if not user.is_active:
            # A deactivated account is not a guess at the password: the password
            # was right. Counting it would let one dead account consume attempts.
            raise InactiveAccountError()

        await self._throttle.clear_email(email=email)
        return user
