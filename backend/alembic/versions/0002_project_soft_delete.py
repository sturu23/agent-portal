"""project soft delete

Projects get `deleted_at` (soft delete) and events.project_id becomes ON DELETE RESTRICT,
so a project's event history can never be detached from it.

Events of projects hard-deleted before this migration already have project_id NULL; their
project rows are gone, so they can't be re-linked (the id is still in `data` for deletes).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01 01:22:33.777997
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint(op.f("fk_events_project_id_projects"), "events", type_="foreignkey")
    op.create_foreign_key(
        op.f("fk_events_project_id_projects"),
        "events",
        "projects",
        ["project_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("fk_events_project_id_projects"), "events", type_="foreignkey")
    op.create_foreign_key(
        op.f("fk_events_project_id_projects"),
        "events",
        "projects",
        ["project_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.drop_column("projects", "deleted_at")
