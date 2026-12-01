"""stored forecasts and backtest scores

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-01 16:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "forecast_fit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("bucket", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("ts_fitted", sa.DateTime(), nullable=False),
        sa.Column("history_days", sa.Float(), nullable=False),
        sa.Column("cold_start", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("bucket", "model", "ts_fitted", name="uq_forecast_fit"),
    )
    op.create_index("ix_forecast_fit_bucket_ts", "forecast_fit", ["bucket", "ts_fitted"])
    op.create_table(
        "forecast",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "fit_id", sa.Integer(), sa.ForeignKey("forecast_fit.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("slot_start", sa.DateTime(), nullable=False),
        sa.Column("p50_pct", sa.Float(), nullable=False),
        sa.Column("p90_pct", sa.Float(), nullable=False),
        sa.Column("basis", sa.String(), nullable=False),
    )
    op.create_index("ix_forecast_fit_id", "forecast", ["fit_id"])
    op.create_index("ix_forecast_slot", "forecast", ["slot_start"])
    op.create_table(
        "forecast_backtest",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("bucket", sa.String(), nullable=False),
        sa.Column("ts_computed", sa.DateTime(), nullable=False),
        sa.Column("period_start", sa.DateTime(), nullable=False),
        sa.Column("weeks", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("p50_loss", sa.Float(), nullable=True),
        sa.Column("p90_loss", sa.Float(), nullable=True),
        sa.Column("points", sa.Integer(), nullable=False),
        sa.Column("fits", sa.Integer(), nullable=False),
    )
    op.create_index("ix_forecast_backtest_bucket_ts", "forecast_backtest", ["bucket", "ts_computed"])


def downgrade() -> None:
    op.drop_index("ix_forecast_backtest_bucket_ts", table_name="forecast_backtest")
    op.drop_table("forecast_backtest")
    op.drop_index("ix_forecast_slot", table_name="forecast")
    op.drop_index("ix_forecast_fit_id", table_name="forecast")
    op.drop_table("forecast")
    op.drop_index("ix_forecast_fit_bucket_ts", table_name="forecast_fit")
    op.drop_table("forecast_fit")
