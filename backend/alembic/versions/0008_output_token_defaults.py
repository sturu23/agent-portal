"""Output token defaults: developers 8000, reviewer/security 3000 (data only).

Seed agents still on the old default get the new one; values I changed stay.

Revision ID: 0008
Revises: 0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REVIEWERS = ("reviewer", "security")


def _set(new: int, old: int, keys: tuple[str, ...], exclude: bool = False) -> None:
    op.execute(
        sa.text(
            "UPDATE agents SET max_output_tokens = :new "
            "WHERE is_seed AND max_output_tokens = :old "
            f"AND {'NOT ' if exclude else ''}(key = ANY(:keys))"
        ).bindparams(new=new, old=old, keys=list(keys))
    )


def upgrade() -> None:
    _set(3000, 2000, REVIEWERS)
    _set(8000, 4000, REVIEWERS, exclude=True)


def downgrade() -> None:
    _set(2000, 3000, REVIEWERS)
    _set(4000, 8000, (*REVIEWERS, "cto"), exclude=True)
