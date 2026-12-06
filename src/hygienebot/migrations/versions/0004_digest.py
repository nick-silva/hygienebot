"""One message per person: what a proposal needs to be shown again among others.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("proposals", sa.Column("speaker", sa.String(length=120), nullable=True))
    op.add_column("proposals", sa.Column("summary", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("proposals") as table:
        table.drop_column("summary")
        table.drop_column("speaker")
