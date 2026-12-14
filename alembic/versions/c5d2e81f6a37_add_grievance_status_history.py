"""add grievance_status_history for the status audit trail

Revision ID: c5d2e81f6a37
Revises: 3c9f2b7a1d54
Create Date: 2026-12-14 10:00:00.000000

One row per status change, plus one row when a complaint is filed. The first row
has ``from_status_id = NULL`` because there was no previous status.

Append-only: there is no ``updated_at`` column. That is deliberate — a record of
a decision must not be editable, and a column that looks editable invites it.

No backfill. Grievances created before this migration have no history rows, and
inventing them would mean writing a timestamp and an actor that were never
recorded. Their timeline starts empty, which is the truth.

Indexes: the composite index serves "history of this grievance, newest first".
The single-column indexes on the three foreign keys keep the RESTRICT checks
(and any "what did this officer change?" query) from scanning the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c5d2e81f6a37"
down_revision: str | Sequence[str] | None = "3c9f2b7a1d54"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "grievance_status_history",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("grievance_id", sa.Uuid(), nullable=False),
        sa.Column("from_status_id", sa.Uuid(), nullable=True),
        sa.Column("to_status_id", sa.Uuid(), nullable=False),
        sa.Column("changed_by_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["grievance_id"],
            ["grievances.id"],
            name=op.f("fk_grievance_status_history_grievance_id_grievances"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["from_status_id"],
            ["grievance_statuses.id"],
            name=op.f("fk_grievance_status_history_from_status_id_grievance_statuses"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["to_status_id"],
            ["grievance_statuses.id"],
            name=op.f("fk_grievance_status_history_to_status_id_grievance_statuses"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["changed_by_id"],
            ["users.id"],
            name=op.f("fk_grievance_status_history_changed_by_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_grievance_status_history")),
    )
    op.create_index(
        op.f("ix_grievance_status_history_from_status_id"),
        "grievance_status_history",
        ["from_status_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_grievance_status_history_to_status_id"),
        "grievance_status_history",
        ["to_status_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_grievance_status_history_changed_by_id"),
        "grievance_status_history",
        ["changed_by_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_grievance_status_history_grievance_id_created_at"),
        "grievance_status_history",
        ["grievance_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        op.f("ix_grievance_status_history_grievance_id_created_at"),
        table_name="grievance_status_history",
    )
    op.drop_index(
        op.f("ix_grievance_status_history_changed_by_id"),
        table_name="grievance_status_history",
    )
    op.drop_index(
        op.f("ix_grievance_status_history_to_status_id"),
        table_name="grievance_status_history",
    )
    op.drop_index(
        op.f("ix_grievance_status_history_from_status_id"),
        table_name="grievance_status_history",
    )
    op.drop_table("grievance_status_history")
