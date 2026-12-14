"""Database access for users: queries only.

The repository is the only layer that writes SQLAlchemy statements. It never
commits: a request may need to create a user *and* something else in one
transaction, and only the service — which knows the whole use case — can decide
when the work is complete. ``create`` flushes, which sends the INSERT so
constraints and defaults apply, but leaves the transaction open.

The same rule holds for the rate-limit counters, with one comment: the limiter
does commit, but at the service layer, because a failed login raises and would
otherwise roll its own counter away.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.users.models import LoginAttempt, User, UserRole


class UserRepository:
    """Reads and writes for the ``users`` table, scoped to one session."""

    def __init__(self, session: AsyncSession) -> None:
        # The session is injected, never created here: the caller owns the
        # transaction (a request, a test, a worker job).
        self._session = session

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        # Session.get uses the identity map, so a user already loaded in this
        # transaction costs no query at all.
        return await self._session.get(User, user_id)

    async def get_by_email(self, email: str) -> User | None:
        result = await self._session.execute(self._by_email(email))
        return result.scalar_one_or_none()

    async def exists_with_email(self, email: str) -> bool:
        """Cheap existence check that does not load the whole row.

        Selects only the id: on a registration path that is about to reject the
        request, there is no reason to hydrate a full ORM object.
        """
        result = await self._session.execute(self._by_email(email).with_only_columns(User.id))
        return result.first() is not None

    async def create(
        self,
        *,
        email: str,
        full_name: str,
        hashed_password: str,
        phone: str | None = None,
        role: UserRole = UserRole.CITIZEN,
    ) -> User:
        """Insert a user and flush, so the row exists inside the transaction.

        Callers pass a *hash*: password hashing happens in the service, because
        it is a policy decision (which algorithm, which parameters) and this
        layer must stay replaceable without touching crypto.

        Duplicate emails are not checked here on purpose — the unique constraint
        is the authority, and a pre-check would race with a concurrent
        registration anyway. The service checks first for a friendly 409; the
        database is what actually guarantees it.
        """
        user = User(
            email=email,
            full_name=full_name,
            hashed_password=hashed_password,
            phone=phone,
            role=role,
        )
        self._session.add(user)
        await self._session.flush()
        return user

    @staticmethod
    def _by_email(email: str):
        """Match on the normalised form.

        ``User`` lower-cases and trims ``email`` on the way in, so comparing
        against the same transformation is enough and keeps the query sargable
        (able to use the unique index). ``func.lower(User.email) = ...`` would
        also match, but it would need a functional index to avoid a full scan —
        and would hide the fact that rows are already normalised.
        """
        return select(User).where(User.email == email.strip().lower())


class LoginAttemptRepository:
    """Reads and writes for the login rate-limit counters.

    Like the user repository, it only flushes. The limiter decides when to
    commit, because it must persist a failure *before* the request raises.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, *, scope: str, key: str, for_update: bool = False) -> LoginAttempt | None:
        statement = select(LoginAttempt).where(LoginAttempt.scope == scope, LoginAttempt.key == key)
        if for_update:
            # Row lock: two simultaneous wrong passwords must not both read
            # failure_count=4 and both write 5. The second waits, then adds to the
            # first one's result.
            statement = statement.with_for_update()
        return await self._session.scalar(statement)

    async def lock_or_create(self, *, scope: str, key: str, now: datetime) -> LoginAttempt:
        """Return the locked row for this key, creating it if it is new.

        INSERT ... ON CONFLICT DO NOTHING, then SELECT ... FOR UPDATE. A plain
        select-then-insert loses a race: both requests see no row, both insert,
        and the loser gets an IntegrityError out of the login endpoint. This form
        makes the loser's insert a no-op, and both then wait on the same row.
        """
        await self._session.execute(
            pg_insert(LoginAttempt)
            .values(scope=scope, key=key, failure_count=0, window_started_at=now)
            .on_conflict_do_nothing(index_elements=["scope", "key"])
        )
        attempt = await self.get(scope=scope, key=key, for_update=True)
        # The row exists either way: we just inserted it, or it was already there.
        assert attempt is not None
        return attempt

    async def delete(self, attempt: LoginAttempt) -> None:
        await self._session.delete(attempt)

    async def delete_older_than(self, cutoff: datetime) -> None:
        """Drop buckets that can no longer block anyone.

        Only rows older than two windows are removed, so an active counter is
        never caught by this statement. Called on each failure: cheap with the
        index, and it keeps a table fed by anonymous attempts bounded.
        """
        await self._session.execute(
            delete(LoginAttempt).where(LoginAttempt.window_started_at < cutoff)
        )
