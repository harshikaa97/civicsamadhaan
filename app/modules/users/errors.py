"""Application errors raised by the users module.

Each one is an ``AppError`` subclass, so the handler in ``app/core/exceptions.py``
turns it into the project's standard envelope with the right status code. The
service raises these instead of returning them or importing FastAPI, which is
what keeps the business layer testable without an HTTP client.

"""

from __future__ import annotations

from app.core.exceptions import AppError


class EmailAlreadyRegisteredError(AppError):
    """409 — the email is already taken.

    This *does* reveal that an address has an account, unlike login, which must
    not. Registration has no way around it: telling someone "registered" when the
    account already belongs to somebody else would be a silent takeover path, and
    sending a vague success message would leave a real user unable to sign up.
    The rule is not "never confirm existence", it's "confirm it only where the
    user cannot avoid learning it anyway".
    """

    status_code = 409
    code = "email_already_registered"
    default_message = "An account with this email already exists."


class InvalidCredentialsError(AppError):
    """401 — the email/password pair did not match.

    One error for two different causes (no such account, wrong password) on
    purpose: distinguishing them turns the login form into an oracle for which
    addresses are registered. The message must not vary either, and the service
    spends the same hashing time on both paths — see
    ``UserService.authenticate``.
    """

    status_code = 401
    code = "invalid_credentials"
    default_message = "Incorrect email or password."
    headers = {"WWW-Authenticate": "Bearer"}


class TooManyLoginAttemptsError(AppError):
    """429 — this account or address has spent its attempts for the window.

    A computed ``Retry-After`` rather than a fixed one: the block ends with the
    window that collected the failures, so the honest answer is the time left.
    Without the header a client can only guess, and guessing clients retry too
    often, which is exactly the traffic the limit exists to stop.

    The message says nothing about the account, because this error is raised for
    an address that has never existed just as for a real one.
    """

    status_code = 429
    code = "rate_limited"
    default_message = "Too many login attempts. Try again later."

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__()
        self.headers = {"Retry-After": str(retry_after_seconds)}


class InactiveAccountError(AppError):
    """403 — the credentials are valid but the account is deactivated.

    Separate from 401 because the client's next step is different: re-entering a
    password will never help, so the app should show "contact support" rather
    than the login form again.

    Raised only *after* the password checks out. Telling someone with a wrong
    password that an account is deactivated would leak that the account exists.
    """

    status_code = 403
    code = "account_inactive"
    default_message = "This account has been deactivated."
