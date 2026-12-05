"""Max turns per agent: developers and QA 12, reviewers 5, CTO 3 (data only).

Seed agents still on their old default get the new one; values I changed stay.

Revision ID: 0011
Revises: 0010
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# key: (old default, new default)
CHANGES = {
    "cto": (10, 3),
    "backend_dev": (30, 12),
    "frontend_dev": (30, 12),
    "qa": (25, 12),
    "reviewer": (8, 5),
    "security": (8, 5),
    "architect": (15, 12),
    "docs_writer": (15, 12),
    "devops": (20, 12),
    "data_analyst": (20, 12),
    "data_scientist": (20, 12),
}


def _set(key: str, old: int, new: int) -> None:
    op.execute(
        sa.text(
            "UPDATE agents SET max_turns = :new WHERE is_seed AND key = :key AND max_turns = :old"
        ).bindparams(new=new, old=old, key=key)
    )


def upgrade() -> None:
    for key, (old, new) in CHANGES.items():
        _set(key, old, new)


def downgrade() -> None:
    for key, (old, new) in CHANGES.items():
        _set(key, new, old)
