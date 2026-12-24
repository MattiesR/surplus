"""a stored answer keeps its notice, such as a chat that goes on in a new session

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-24 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_message", sa.Column("notice", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("chat_message", "notice")
