"""Tests for app.core.config.

These run without Docker, a database or a running app: configuration is pure
input-to-validated-object transformation, which is exactly why it is worth
testing first.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings

VALID_URL = "postgresql+asyncpg://civic:hunter2@localhost:5432/civicsamadhaan"
TEST_JWT_SECRET = "test-only-jwt-secret-key-0123456789abcdef"

# Every variable these settings read. Cleared before each test so results do not
# depend on the developer's .env or on the shell that launched pytest.
_MANAGED_VARS = (
    "APP_NAME",
    "ENV",
    "DEBUG",
    "LOG_LEVEL",
    "API_V1_PREFIX",
    "DATABASE_URL",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "JWT_SECRET_KEY",
    "JWT_ALGORITHM",
    "ACCESS_TOKEN_EXPIRE_MINUTES",
)


@pytest.fixture(autouse=True)
def clean_settings_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _MANAGED_VARS:
        monkeypatch.delenv(name, raising=False)
    # A valid signing key is supplied for every test, so each case states its
    # own inputs instead of inheriting the developer's environment.
    monkeypatch.setenv("JWT_SECRET_KEY", TEST_JWT_SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def make_settings(**overrides: object) -> Settings:
    """Build Settings from explicit arguments only (``_env_file=None``)."""
    return Settings(_env_file=None, **overrides)


def test_defaults_when_only_database_url_is_given() -> None:
    settings = make_settings(database_url=VALID_URL)

    assert settings.app_name == "CivicSamadhaan"
    assert settings.env == "dev"
    assert settings.debug is False
    assert settings.log_level == "INFO"
    assert settings.api_v1_prefix == "/api/v1"
    assert settings.postgres_port == 5432
    assert settings.is_dev is True
    assert settings.is_prod is False


def test_database_url_is_required() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings()

    assert "database_url" in str(exc_info.value)


def test_jwt_secret_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET_KEY")

    with pytest.raises(ValidationError) as exc_info:
        make_settings(database_url=VALID_URL)

    assert "jwt_secret_key" in str(exc_info.value)


def test_short_jwt_secret_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(database_url=VALID_URL, jwt_secret_key="too-short")


def test_placeholder_jwt_secret_is_rejected() -> None:
    """Copying the .env.example value must fail loudly, not sign real tokens."""
    with pytest.raises(ValidationError) as exc_info:
        make_settings(
            database_url=VALID_URL,
            jwt_secret_key="dev-only-placeholder-change-this-0123456789abcdef",
        )

    assert "placeholder" in str(exc_info.value)


def test_token_lifetime_defaults_to_thirty_minutes() -> None:
    settings = make_settings(database_url=VALID_URL)

    assert settings.access_token_expire_minutes == 30
    assert settings.jwt_algorithm == "HS256"


def test_absurd_token_lifetime_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(database_url=VALID_URL, access_token_expire_minutes=60 * 24 * 365)


def test_sync_database_url_is_rejected_with_a_helpful_message() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(database_url="postgresql://civic:hunter2@localhost:5432/civicsamadhaan")

    message = str(exc_info.value)
    assert "asyncpg" in message
    assert "postgresql" in message


def test_unknown_env_value_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(database_url=VALID_URL, env="staging")


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("/api/v1", "/api/v1"),
        ("api/v1", "/api/v1"),
        ("/api/v1/", "/api/v1"),
        ("/api/v2/nested/", "/api/v2/nested"),
    ],
)
def test_api_prefix_is_normalised(given: str, expected: str) -> None:
    settings = make_settings(database_url=VALID_URL, api_v1_prefix=given)
    assert settings.api_v1_prefix == expected


def test_empty_api_prefix_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(database_url=VALID_URL, api_v1_prefix="/")


def test_log_level_is_case_insensitive() -> None:
    settings = make_settings(database_url=VALID_URL, log_level="debug")
    assert settings.log_level == "DEBUG"


def test_environment_variables_are_read_and_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    monkeypatch.setenv("DEBUG", "true")
    monkeypatch.setenv("POSTGRES_PORT", "6543")

    settings = Settings(_env_file=None)

    assert settings.database_url == VALID_URL
    assert settings.debug is True
    assert settings.postgres_port == 6543


def test_unrelated_environment_variables_are_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOME_CI_VARIABLE", "does-not-matter")
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    settings = Settings(_env_file=None)

    assert settings.env == "dev"


def test_password_is_not_exposed_by_repr() -> None:
    settings = make_settings(database_url=VALID_URL)

    text = repr(settings)
    assert "hunter2" not in text
    assert "change-me" not in text
    assert TEST_JWT_SECRET not in text


def test_get_settings_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)

    first = get_settings()
    second = get_settings()

    assert first is second


def test_cache_clear_produces_a_fresh_object(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", VALID_URL)
    first = get_settings()

    get_settings.cache_clear()
    monkeypatch.setenv("ENV", "test")
    second = get_settings()

    assert second is not first
    assert second.env == "test"
    assert second.is_test is True
