"""add login_attempts for login rate limiting

Revision ID: 3c9f2b7a1d54
Revises: a1eba73e0d2a
Create Date: 2026-12-13 16:05:00.000000

One row per throttling key: an account (``scope='email'``) or a client address
(``scope='ip'``). The key itself is a SHA-256 hash, so this table never becomes a
list of the email addresses people tried to log in with.

Why a table and not process memory: the counter must be shared by every worker
and every container, and it must survive a restart. Otherwise an attacker's five
guesses per process become five per process *per restart*, and the limit is a
matter of luck.

Indexes: the unique constraint makes the atomic upsert possible; the index on
``window_started_at`` supports the cleanup delete.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c9f2b7a1d54"
down_revision: str | Sequence[str] | None = "a1eba73e0d2a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "login_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        # 'email' or 'ip' — the check constraint below keeps a typo from creating
        # a third, silently useless bucket.
        sa.Column("scope", sa.String(length=8), nullable=False),
        # SHA-256 hex digest: 64 characters, fixed length regardless of input.
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("scope IN ('email', 'ip')", name=op.f("ck_login_attempts_scope")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_login_attempts")),
        sa.UniqueConstraint("scope", "key", name=op.f("uq_login_attempts_scope")),
    )
    op.create_index(
        op.f("ix_login_attempts_window_started_at"),
        "login_attempts",
        ["window_started_at"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_login_attempts_window_started_at"), table_name="login_attempts")
    op.drop_table("login_attempts")
