"""which commit merged a run, and whether Surplus did that by itself

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-26 23:30:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("run") as batch:
        batch.add_column(sa.Column("merge_sha", sa.String(), nullable=True))
        batch.add_column(sa.Column("auto_merged", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("run") as batch:
        batch.drop_column("auto_merged")
        batch.drop_column("merge_sha")
