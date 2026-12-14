"""Application configuration.

This module is the single source of settings for the whole backend. Every value
comes from an environment variable, optionally loaded from a `.env` file.

Two rules keep configuration sane:

1. Nothing else in the codebase calls ``os.getenv``. Modules call
   ``get_settings()`` instead, so there is exactly one place where a variable
   name is spelled, typed and validated.
2. Values are validated when the process starts, not when a request happens to
   touch them. A missing or malformed value should stop the app at boot with a
   readable error instead of failing later in the middle of a request.

The ``.env`` path is resolved relative to the current working directory, so the
app must be started from the project root (the Dockerfile sets a WORKDIR that
does this for you).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Env = Literal["dev", "test", "prod"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

# Secrets that appear in documentation, examples or tutorials. Shipping one of
# these is the same as having no signing key at all: anyone who has read the
# repository can forge a token for any user, including an admin.
_PLACEHOLDER_SECRETS = frozenset(
    {
        "dev-only-placeholder-change-this-0123456789abcdef",
        "change-me",
        "secret",
        "changethis",
    }
)


class Settings(BaseSettings):
    """Typed, validated view of the environment."""

    model_config = SettingsConfigDict(
        # Load .env if present. Real environment variables always win over it.
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        # Unknown variables (e.g. POSTGRES_* read by docker-compose, CI vars)
        # must not crash the app.
        extra="ignore",
    )

    app_name: str = "CivicSamadhaan"
    env: Env = "dev"
    debug: bool = False
    log_level: LogLevel = "INFO"
    api_v1_prefix: str = "/api/v1"

    postgres_user: str = "civic"
    postgres_password: str = Field(default="change-me", repr=False)
    postgres_db: str = "civicsamadhaan"
    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5432, ge=1, le=65535)

    # Required: there is no sensible default for where the database lives.
    # repr=False keeps a password out of logs and exception dumps.
    database_url: str = Field(repr=False)

    # --- authentication -----------------------------------------------------
    # Required, not defaulted. A convenient default secret is one that every
    # deployment of this codebase shares, which makes forging tokens trivial.
    # min_length=32 is roughly the entropy floor for an HS256 key; shorter keys
    # are brute-forceable offline against any token you have ever issued.
    jwt_secret_key: str = Field(repr=False, min_length=32)

    # Single algorithm, pinned. The decoder must never take the algorithm from
    # the token's own header; see app/core/security.py.
    jwt_algorithm: Literal["HS256"] = "HS256"

    # Short enough to limit the damage from a stolen token, long enough that
    # nobody is re-authenticating mid-task. Capped at one day so a typo like
    # "43200" cannot silently create month-long tokens.
    access_token_expire_minutes: int = Field(default=30, ge=1, le=1440)

    # --- login rate limiting ------------------------------------------------
    # Failures, not requests: a successful login clears the account's counter.
    # Per account is deliberately strict (5 guesses is not a typo), per address
    # looser, because an office or a household shares one public address.
    login_max_failures_per_email: int = Field(default=5, ge=1, le=100)
    login_max_failures_per_ip: int = Field(default=20, ge=1, le=1000)

    # A block lasts until the end of the window that collected the failures, so
    # retrying never extends it and a locked-out user always recovers within this
    # many minutes without help.
    login_attempt_window_minutes: int = Field(default=15, ge=1, le=1440)

    @field_validator("api_v1_prefix")
    @classmethod
    def _normalise_api_prefix(cls, value: str) -> str:
        """Accept ``api/v1``, ``/api/v1/`` and store ``/api/v1``.

        APIRouter(prefix=...) concatenates prefixes verbatim, so a stray or
        missing slash produces URLs like ``//api/v1/health`` that are annoying
        to debug. Normalise once, here.
        """
        prefix = "/" + value.strip().strip("/")
        if prefix == "/":
            raise ValueError("api_v1_prefix must not be empty")
        return prefix

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("jwt_secret_key")
    @classmethod
    def _reject_known_placeholder_secrets(cls, value: str) -> str:
        """Refuse the example key, so a copy-paste .env cannot reach production.

        This catches the realistic mistake (someone commits the documented
        value) and not the theoretical one (someone commits a genuinely random
        key), which no amount of validation can detect.
        """
        secret = value.strip()
        if secret in _PLACEHOLDER_SECRETS:
            raise ValueError(
                "jwt_secret_key is a documented placeholder. Generate a real key: "
                'python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        return value

    @field_validator("database_url")
    @classmethod
    def _require_async_postgres_driver(cls, value: str) -> str:
        """Reject a sync URL early.

        ``postgresql://user:pw@host/db`` is a perfectly valid SQLAlchemy URL and
        will fail deep inside asyncpg with a confusing message. Catching it here
        turns that into one clear sentence at startup.
        """
        if not value.startswith("postgresql+asyncpg://"):
            driver = value.split("://", 1)[0]
            raise ValueError(
                "database_url must use the asyncpg driver, e.g. "
                "postgresql+asyncpg://user:password@localhost:5432/dbname "
                f"(got {driver!r})"
            )
        return value

    @property
    def is_dev(self) -> bool:
        return self.env == "dev"

    @property
    def is_test(self) -> bool:
        return self.env == "test"

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings object.

    ``lru_cache`` means the environment is parsed once per process: calling
    this from a FastAPI dependency (and therefore on every request) costs a
    dictionary lookup, not a file read. Tests call
    ``get_settings.cache_clear()`` to start from a clean slate.
    """
    return Settings()
