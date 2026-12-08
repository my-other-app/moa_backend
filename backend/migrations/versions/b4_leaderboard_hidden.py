"""Leaderboard opt-out (batch 4): users.leaderboard_hidden boolean NOT NULL
DEFAULT false (a constant default: catalogue-only, no rewrite of users).

Revision ID: b4_leaderboard_hidden
Revises: b4_guidelines
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_leaderboard_hidden"
down_revision = "b4_guidelines"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("users", sa.Column("leaderboard_hidden", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("users", "leaderboard_hidden")
