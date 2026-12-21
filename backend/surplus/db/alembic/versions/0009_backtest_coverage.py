"""slots a backtest scored

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-21 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("forecast_backtest") as batch:
        batch.add_column(sa.Column("scored_start", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("scored_end", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("forecast_backtest") as batch:
        batch.drop_column("scored_end")
        batch.drop_column("scored_start")
