"""Unit tests for the crypto layer.

No app, no database, no HTTP: these are the tests that must pass before anything
that *uses* authentication is trusted. Each one corresponds to a specific way
authentication breaks.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.config import get_settings
from app.core.security import (
    TokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_dummy_password,
    verify_password,
)


def _b64url(data: dict[str, object]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


# --- password hashing -------------------------------------------------------


def test_hash_uses_argon2id_and_hides_the_password() -> None:
    hashed = hash_password("correct horse battery staple")

    assert hashed.startswith("$argon2id$")
    assert "correct horse battery staple" not in hashed


def test_same_password_hashes_differently() -> None:
    """A random salt per hash, so identical passwords are not identical rows."""
    assert hash_password("same-password") != hash_password("same-password")


def test_verify_accepts_the_correct_password() -> None:
    assert verify_password("s3cret-passphrase", hash_password("s3cret-passphrase")) is True


def test_verify_rejects_a_wrong_password() -> None:
    assert verify_password("wrong-password", hash_password("s3cret-passphrase")) is False


def test_verify_rejects_a_malformed_hash() -> None:
    """A corrupted column must fail the login, not raise a 500."""
    assert verify_password("anything", "not-a-real-hash") is False


def test_dummy_verification_never_raises() -> None:
    verify_dummy_password("anything-at-all")


# --- tokens -----------------------------------------------------------------


def test_token_round_trip() -> None:
    token = create_access_token(subject="user-123", role="citizen")
    claims = decode_access_token(token)

    assert claims["sub"] == "user-123"
    assert claims["role"] == "citizen"


def test_token_contains_expiry_and_issued_at() -> None:
    claims = decode_access_token(create_access_token(subject="u", role="citizen"))

    assert claims["exp"] > claims["iat"]
    assert claims["exp"] - claims["iat"] == get_settings().access_token_expire_minutes * 60


def test_expired_token_is_rejected() -> None:
    token = create_access_token(subject="u", role="citizen", expires_delta=timedelta(minutes=-1))

    with pytest.raises(TokenError):
        decode_access_token(token)


def test_token_signed_with_another_secret_is_rejected() -> None:
    payload = {
        "sub": "u",
        "role": "admin",
        "type": "access",
        "iat": datetime.now(UTC),
        "exp": datetime.now(UTC) + timedelta(minutes=5),
    }
    forged = jwt.encode(payload, "an-attackers-secret-an-attackers-secret", algorithm="HS256")

    with pytest.raises(TokenError):
        decode_access_token(forged)


def test_tampered_payload_is_rejected() -> None:
    """Changing one character of the signed body must invalidate the signature."""
    header, body, signature = create_access_token(subject="u", role="citizen").split(".")

    with pytest.raises(TokenError):
        decode_access_token(f"{header}.{body[:-2]}AA.{signature}")


def test_alg_none_token_is_rejected() -> None:
    """The classic JWT bypass: an unsigned token claiming ``alg: none``."""
    now = int(datetime.now(UTC).timestamp())
    unsigned = ".".join(
        [
            _b64url({"alg": "none", "typ": "JWT"}),
            _b64url(
                {
                    "sub": "attacker",
                    "role": "admin",
                    "type": "access",
                    "iat": now,
                    "exp": now + 300,
                }
            ),
            "",
        ]
    )

    with pytest.raises(TokenError):
        decode_access_token(unsigned)


def test_token_without_expiry_is_rejected() -> None:
    """A token with no ``exp`` would otherwise be valid forever."""
    settings = get_settings()
    token = jwt.encode(
        {"sub": "u", "type": "access", "iat": datetime.now(UTC)},
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )

    with pytest.raises(TokenError):
        decode_access_token(token)


def test_token_of_the_wrong_type_is_rejected() -> None:
    settings = get_settings()
    token = jwt.encode(
        {
            "sub": "u",
            "role": "citizen",
            "type": "refresh",
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )

    with pytest.raises(TokenError):
        decode_access_token(token)
