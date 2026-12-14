"""Password hashing and JWT primitives.

Everything in this module is a pure function: no database session, no FastAPI
request, no settings except through ``get_settings()``. That is deliberate — the
security-critical code is the easiest thing in an application to get subtly
wrong, so it lives where it can be unit-tested against a known input without
standing up an app or a Postgres.

Two cryptographic choices, both from the current FastAPI/OWASP guidance:

* **Argon2id** for passwords, via ``pwdlib``. Memory-hard, so a stolen hash
  cannot be cheaply brute-forced on GPUs. Passwords are *hashed*, never
  encrypted: there is no key that turns a hash back into a password.
* **HS256** for tokens, via ``PyJWT``. A symmetric secret is the right call
  while one service both issues and verifies tokens; asymmetric keys (RS256)
  only earn their complexity once another service must verify without being
  able to *issue*.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

import jwt
from pwdlib import PasswordHash

from app.core.config import get_settings

# Marks the purpose of a token. If refresh tokens are added later, they get a
# different value here, and an access token can never be used in their place.
ACCESS_TOKEN_TYPE: Final[str] = "access"


class TokenError(Exception):
    """A token that cannot be trusted, for any reason.

    Deliberately one exception rather than one per failure mode: every cause
    (expired, bad signature, malformed, wrong type) results in the same 401 and
    the same message to the client. Telling an attacker *why* a token failed is
    free information. The reason is still recorded in the log by the caller.
    """


# ``PasswordHash.recommended()`` currently means Argon2id with pwdlib's tuned
# defaults. One instance is reused because the parameters are read from it on
# every call; constructing it per request would re-parse them each time.
_password_hash: Final[PasswordHash] = PasswordHash.recommended()

# A hash of a throwaway password, computed once at import.
#
# It exists to make "no such user" cost the same as "wrong password". Argon2 is
# intentionally slow (~50-100 ms); if the unknown-email path skipped hashing it
# would return in ~1 ms and anyone could measure the difference to discover which
# addresses have accounts. This is user enumeration by stopwatch, and it is the
# detail most login implementations miss.
_DUMMY_PASSWORD: Final[str] = "civicsamadhaan-dummy-password"
_DUMMY_HASH: Final[str] = _password_hash.hash(_DUMMY_PASSWORD)


def hash_password(password: str) -> str:
    """Hash a password for storage.

    The returned string embeds the algorithm, its parameters and a random salt
    (``$argon2id$v=19$m=...$<salt>$<hash>``), so hashes stay verifiable even
    after the parameters are tuned upward.
    """
    return _password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Check a password against a stored hash.

    Returns a bool for every input, including a malformed hash. A corrupted row
    must mean "this login fails", never "this request returns 500".
    """
    try:
        return _password_hash.verify(plain_password, hashed_password)
    except Exception:  # noqa: BLE001 - a bad hash is a failed login, not a crash
        return False


def verify_dummy_password(plain_password: str) -> None:
    """Burn the same CPU time as a real verification, then discard the result.

    Called by the login path when no user matches the submitted email, so the
    two failure paths are indistinguishable by timing.
    """
    verify_password(plain_password, _DUMMY_HASH)


def create_access_token(
    *,
    subject: str,
    role: str,
    expires_delta: timedelta | None = None,
) -> str:
    """Issue a signed access token for a user.

    ``subject`` is the user's id as a string. PyJWT requires ``sub`` to be a
    string, and passing a UUID object raises at encode time in recent versions.

    ``role`` is copied into the token so guards can reject a request without a
    database round-trip. The trade-off: a user demoted from admin keeps admin
    access until their token expires. At a 30-minute expiry that is acceptable;
    if role changes ever need to be instant, the guard has to load the user.
    """
    settings = get_settings()
    now = datetime.now(UTC)
    expires_at = now + (expires_delta or timedelta(minutes=settings.access_token_expire_minutes))

    payload = {
        "sub": subject,
        "role": role,
        "type": ACCESS_TOKEN_TYPE,
        # iat/exp are integers in the token; passing aware datetimes lets PyJWT
        # do the conversion, and the timezone prevents an off-by-hours bug.
        "iat": now,
        "exp": expires_at,
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    """Verify a token and return its claims, or raise ``TokenError``.

    ``algorithms=[...]`` is not optional. Without an explicit list PyJWT (and
    most JWT libraries in most languages) will believe the algorithm named in
    the token's own header, which allows an attacker to submit
    ``{"alg": "none"}`` and have the signature check skipped entirely. Passing
    exactly the one algorithm this service issues is the fix.
    """
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            # Reject tokens that merely lack an expiry or a subject instead of
            # treating them as eternal and anonymous.
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("token expired") from exc
    except jwt.InvalidTokenError as exc:
        # Covers a bad signature, a malformed token and an unknown algorithm.
        raise TokenError("invalid token") from exc

    if payload.get("type") != ACCESS_TOKEN_TYPE:
        # A future refresh token must not open the same doors as an access one.
        raise TokenError("unexpected token type")

    return payload
