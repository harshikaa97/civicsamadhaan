"""drop health checks table

Revision ID: a1eba73e0d2a
Revises: 4a50f525c0e7
Create Date: 2026-12-06 13:58:47.988075

``health_checks`` was scaffolding from the first milestone: one row per manual
database smoke check, used to prove the model -> Alembic -> Postgres path worked
end to end. The domain tables now exercise that path on every test run, so both
the model and the table go.

Backward-only cleanup: no existing revision is edited or deleted. This revision
drops the table, and its ``downgrade`` rebuilds it exactly as ``797a1757ccae``
created it, so the history still replays in both directions.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1eba73e0d2a"
down_revision: str | Sequence[str] | None = "4a50f525c0e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_table("health_checks")


def downgrade() -> None:
    """Downgrade schema."""
    op.create_table(
        "health_checks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(
            "checked_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_health_checks")),
    )
