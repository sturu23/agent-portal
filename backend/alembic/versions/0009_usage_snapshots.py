"""Usage history: one row per reported Claude Pro usage (sidebar bars, Overview chart).

Seeds one row from the usage currently stored on the Claude Code account.

Revision ID: 0009
Revises: 0008
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "usage_snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("five_hour_pct", sa.Float(), nullable=True),
        sa.Column("five_hour_resets_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("seven_day_pct", sa.Float(), nullable=True),
        sa.Column("seven_day_resets_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_usage_snapshots_taken_at", "usage_snapshots", ["taken_at"])
    op.execute(
        """
        INSERT INTO usage_snapshots (taken_at, source, five_hour_pct, five_hour_resets_at,
                                     seven_day_pct, seven_day_resets_at)
        SELECT (meta->'usage'->>'checked_at')::timestamptz, 'run',
               (meta->'usage'->>'five_hour_pct')::float,
               (meta->'usage'->>'five_hour_resets_at')::timestamptz,
               (meta->'usage'->>'seven_day_pct')::float,
               (meta->'usage'->>'seven_day_resets_at')::timestamptz
        FROM accounts
        WHERE provider = 'claude_code' AND meta->'usage'->>'checked_at' IS NOT NULL
        """
    )


def downgrade() -> None:
    op.drop_index("ix_usage_snapshots_taken_at", table_name="usage_snapshots")
    op.drop_table("usage_snapshots")
