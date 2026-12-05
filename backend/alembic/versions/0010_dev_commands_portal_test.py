"""Developer commands: only `portal-test` (specific tests) and `npm run build` (data only).

A stored `dev_commands` setting that still has the old default commands (pytest, ruff,
mypy, npm test/lint/build, pip install) gets the new ones; a list I edited stays.

Revision ID: 0010
Revises: 0009
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = {
    "prefix": [
        "pytest",
        "python -m pytest",
        "ruff",
        "python -m ruff",
        "mypy",
        "python -m mypy",
        "npm test",
        "npm run test",
        "npm run lint",
        "npm run build",
    ],
    "exact": ["pip install -r requirements.txt", "python -m pip install -r requirements.txt"],
}
NEW = {"prefix": ["portal-test", "npm run build"], "exact": []}


def _swap(src: dict, dst: dict) -> None:
    conn = op.get_bind()
    row = conn.execute(sa.text("SELECT value FROM settings WHERE key = 'dev_commands'")).first()
    if row is None:
        return
    value = row[0] if isinstance(row[0], dict) else json.loads(row[0])
    if value.get("prefix") == src["prefix"] and value.get("exact") == src["exact"]:
        conn.execute(
            sa.text("UPDATE settings SET value = CAST(:v AS jsonb) WHERE key = 'dev_commands'"),
            {"v": json.dumps({**value, **dst})},
        )


def upgrade() -> None:
    _swap(OLD, NEW)


def downgrade() -> None:
    _swap(NEW, OLD)
