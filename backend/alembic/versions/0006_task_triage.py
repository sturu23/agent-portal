"""task triage: needs_triage, triage_count

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-02 13:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tasks", sa.Column("needs_triage", sa.Boolean(), server_default="false", nullable=False)
    )
    op.add_column(
        "tasks", sa.Column("triage_count", sa.SmallInteger(), server_default="0", nullable=False)
    )


def downgrade() -> None:
    op.drop_column("tasks", "triage_count")
    op.drop_column("tasks", "needs_triage")
