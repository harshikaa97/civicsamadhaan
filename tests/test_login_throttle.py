"""Unit tests for the login throttle's policy.

No HTTP here: the limits are shrunk to 2 or 3 attempts so each test states its
rule in one line, and time is passed in, so the 15-minute window is tested in
microseconds instead of minutes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.users.errors import TooManyLoginAttemptsError
from app.modules.users.models import LoginAttempt
from app.modules.users.throttle import LoginThrottle

EMAIL = "asha@example.com"
OTHER_EMAIL = "ravi@example.com"
IP = "203.0.113.7"
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def make_throttle(session: AsyncSession, **overrides: int) -> LoginThrottle:
    """A throttle with small limits, so a test does not need 5 real hashes."""
    return LoginThrottle(session, settings=get_settings().model_copy(update=overrides))


async def fail_n(throttle: LoginThrottle, count: int, **kwargs: object) -> None:
    for _ in range(count):
        await throttle.record_failure(**kwargs)  # type: ignore[arg-type]


# --- per account ------------------------------------------------------------


async def test_five_failures_block_the_account(db_session: AsyncSession) -> None:
    throttle = LoginThrottle(db_session)

    for _ in range(5):
        await throttle.record_failure(email=EMAIL, now=NOW)

    with pytest.raises(TooManyLoginAttemptsError) as caught:
        await throttle.check(email=EMAIL, now=NOW)

    retry_after = int(caught.value.headers["Retry-After"])
    assert 1 <= retry_after <= 900


async def test_four_failures_do_not_block(db_session: AsyncSession) -> None:
    throttle = LoginThrottle(db_session)

    for _ in range(4):
        await throttle.record_failure(email=EMAIL, now=NOW)

    await throttle.check(email=EMAIL, now=NOW)  # must not raise


async def test_the_block_expires_with_its_window(db_session: AsyncSession) -> None:
    """Fixed window: the way back in needs no administrator."""
    throttle = LoginThrottle(db_session)
    for _ in range(5):
        await throttle.record_failure(email=EMAIL, now=NOW)

    later = NOW + timedelta(minutes=get_settings().login_attempt_window_minutes + 1)
    await throttle.check(email=EMAIL, now=later)  # must not raise


async def test_a_new_window_starts_the_count_again(db_session: AsyncSession) -> None:
    throttle = make_throttle(
        db_session, login_max_failures_per_email=2, login_attempt_window_minutes=10
    )
    await fail_n(throttle, 2, email=EMAIL, now=NOW)

    later = NOW + timedelta(minutes=11)
    await throttle.record_failure(email=EMAIL, now=later)

    # One failure in the new window, not three: not blocked.
    await throttle.check(email=EMAIL, now=later)


async def test_another_account_is_not_affected(db_session: AsyncSession) -> None:
    throttle = LoginThrottle(db_session)
    for _ in range(5):
        await throttle.record_failure(email=EMAIL, now=NOW)

    await throttle.check(email=OTHER_EMAIL, now=NOW)  # must not raise


async def test_email_case_does_not_open_a_new_bucket(db_session: AsyncSession) -> None:
    throttle = make_throttle(db_session, login_max_failures_per_email=2)
    await fail_n(throttle, 2, email=EMAIL, now=NOW)

    with pytest.raises(TooManyLoginAttemptsError):
        await throttle.check(email="  ASHA@Example.COM ", now=NOW)


# --- per client address -----------------------------------------------------


async def test_one_address_blocks_across_accounts(db_session: AsyncSession) -> None:
    """The spraying attack: one password, many emails, one attempt each."""
    throttle = make_throttle(db_session, login_max_failures_per_ip=3)

    for index in range(3):
        await throttle.record_failure(email=f"user{index}@example.com", client_ip=IP, now=NOW)

    with pytest.raises(TooManyLoginAttemptsError):
        await throttle.check(email="someone-new@example.com", client_ip=IP, now=NOW)


async def test_a_successful_login_clears_the_account_but_not_the_address(
    db_session: AsyncSession,
) -> None:
    """Resetting the address budget would let one working account clear it."""
    throttle = make_throttle(db_session, login_max_failures_per_ip=5)

    await fail_n(throttle, 2, email=EMAIL, client_ip=IP, now=NOW)
    await throttle.clear_email(email=EMAIL)

    await throttle.check(email=EMAIL, client_ip=IP, now=NOW)  # account cleared

    rows = (await db_session.scalars(select(LoginAttempt))).all()
    assert [(row.scope, row.failure_count) for row in rows] == [("ip", 2)]


# --- storage details --------------------------------------------------------


async def test_buckets_store_hashes_not_addresses(db_session: AsyncSession) -> None:
    throttle = LoginThrottle(db_session)

    await throttle.record_failure(email=EMAIL, now=NOW)

    row = await db_session.scalar(select(LoginAttempt))
    assert row is not None
    assert row.key != EMAIL
    assert EMAIL not in row.key
    assert len(row.key) == 64


async def test_expired_buckets_are_deleted(db_session: AsyncSession) -> None:
    """Otherwise the table grows forever with addresses that are not accounts."""
    throttle = make_throttle(db_session, login_attempt_window_minutes=15)

    await throttle.record_failure(email=EMAIL, now=NOW)
    # An hour later, the cleanup cutoff is 30 minutes ago, so the first row goes.
    await throttle.record_failure(email=OTHER_EMAIL, now=NOW + timedelta(minutes=60))

    rows = (await db_session.scalars(select(LoginAttempt))).all()
    assert len(rows) == 1
    assert rows[0].failure_count == 1
