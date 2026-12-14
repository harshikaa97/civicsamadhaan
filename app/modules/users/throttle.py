"""Login rate limiting: stop password guessing before it becomes profitable.

Two budgets are spent on every failed login, both stored in Postgres so every
worker sees the same numbers:

* **per account** (5 failures per 15 minutes) stops one address being guessed.
* **per client address** (20 per 15 minutes) stops one password being sprayed
  across thousands of addresses, where each account only ever sees one attempt.

Design choices worth knowing:

* **Only failures are counted.** A successful login clears the account bucket.
  Counting every request would punish people who use the product normally.
* **The check runs before the password is hashed.** A blocked attempt costs one
  indexed SELECT instead of ~60 ms of Argon2, so the limit also reduces the CPU
  cost of a flood rather than multiplying it.
* **The keys are hashed.** A table of emails someone tried to log in with is a
  privacy problem; a table of SHA-256 digests is not.
* **The window is fixed, not sliding.** A block lasts until the window that
  collected the failures ends, so a wrong guess can never extend it. A user who
  was locked out always gets back in within 15 minutes without help.
* **A wrong answer looks the same for an unknown email.** The buckets are keyed
  by what was submitted, so a 429 says nothing about whether the account exists.

The known cost of any lockout: someone who knows an email can spend five wrong
passwords and keep the real user out for 15 minutes. The per-address limit and
the short window keep that cheap. The alternative — never blocking, only slowing
down — gives no hard stop.
"""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.modules.users.errors import TooManyLoginAttemptsError
from app.modules.users.repository import LoginAttemptRepository

EMAIL_SCOPE = "email"
IP_SCOPE = "ip"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _key(scope: str, value: str) -> str:
    """Fixed-length, non-reversible key for one bucket.

    Lower-cased and trimmed first, so ``Asha@Example.com`` and
    ``asha@example.com `` land in the same bucket — otherwise the email limit is
    trivially bypassed by changing letter case.
    """
    return hashlib.sha256(f"{scope}:{value.strip().lower()}".encode()).hexdigest()


class LoginThrottle:
    """Reads and updates the login buckets. Owns its commits."""

    def __init__(self, session: AsyncSession, settings: Settings | None = None) -> None:
        self._session = session
        self._attempts = LoginAttemptRepository(session)
        # Injectable so tests can use a 2-attempt budget without touching the
        # process-wide settings object.
        self._settings = settings or get_settings()

    def _targets(self, email: str, client_ip: str | None) -> tuple[tuple[str, str, int], ...]:
        targets = [(EMAIL_SCOPE, email, self._settings.login_max_failures_per_email)]
        if client_ip:
            targets.append((IP_SCOPE, client_ip, self._settings.login_max_failures_per_ip))
        return tuple(targets)

    async def check(
        self, *, email: str, client_ip: str | None = None, now: datetime | None = None
    ) -> None:
        """Raise 429 if this account or this address is currently blocked."""
        current = now or _utcnow()

        for scope, value, _limit in self._targets(email, client_ip):
            attempt = await self._attempts.get(scope=scope, key=_key(scope, value))
            if attempt is None or attempt.blocked_until is None:
                continue

            if attempt.blocked_until > current:
                # Round up: Retry-After is whole seconds, and 0 would invite an
                # immediate retry.
                retry_after = max(1, math.ceil((attempt.blocked_until - current).total_seconds()))
                raise TooManyLoginAttemptsError(retry_after)

    async def record_failure(
        self, *, email: str, client_ip: str | None = None, now: datetime | None = None
    ) -> None:
        """Count one failed login against both budgets, then commit.

        The commit is the important line. The login request is about to raise
        401, which rolls the session back; without an explicit commit here the
        counter would be discarded every time and the limit would never fire.
        """
        current = now or _utcnow()
        window = timedelta(minutes=self._settings.login_attempt_window_minutes)

        for scope, value, limit in self._targets(email, client_ip):
            attempt = await self._attempts.lock_or_create(
                scope=scope, key=_key(scope, value), now=current
            )

            if current - attempt.window_started_at >= window:
                # The previous window is over. Start a fresh one rather than
                # carrying old failures forward, which would block someone
                # forever after a few bad days.
                attempt.failure_count = 1
                attempt.window_started_at = current
                attempt.blocked_until = None
            else:
                attempt.failure_count += 1

            if attempt.failure_count >= limit and attempt.blocked_until is None:
                # Fixed window: the block ends with the window, so retrying never
                # extends it.
                attempt.blocked_until = attempt.window_started_at + window

        # Bounded, indexed cleanup of buckets that can no longer block anyone.
        await self._attempts.delete_older_than(current - window * 2)
        await self._session.commit()

    async def clear_email(self, *, email: str) -> None:
        """Forget the account's failures after a successful login.

        Deliberately does not touch the address bucket. If one valid login reset
        it, an attacker with any working account could clear their address budget
        between guesses and spray without limit.
        """
        attempt = await self._attempts.get(scope=EMAIL_SCOPE, key=_key(EMAIL_SCOPE, email))
        if attempt is not None:
            await self._attempts.delete(attempt)
            await self._session.commit()


__all__ = ["EMAIL_SCOPE", "IP_SCOPE", "LoginThrottle"]
