"""The door shuts 30 minutes after the end for new events (batch 3).

events.close_after_minutes keeps every existing event's value (240 unless a
club changed it); only the column's default becomes 30. Catalogue-only.

Downgrade puts the default back to 240.

Revision ID: b3_door_shut_default
Revises: b3_door_open_before
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_door_shut_default"
down_revision = "b3_door_open_before"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.alter_column("events", "close_after_minutes", server_default=sa.text("30"))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.alter_column("events", "close_after_minutes", server_default=sa.text("240"))
