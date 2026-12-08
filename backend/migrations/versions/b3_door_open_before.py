"""The gate's opening time per event (batch 3, owner decision (c)).

events.open_before_minutes integer NOT NULL: how long before the start an
`auto` door opens. Added with DEFAULT 1440 (a constant default: catalogue-only
on Postgres 11+, no table rewrite), so every existing event keeps today's
"a day before"; the default then becomes 30, so new events open half an hour
before the start. Both statements take the table lock for an instant only
(lock_timeout 3 s).

Downgrade drops the column (the gate goes back to the fixed day before).

Revision ID: b3_door_open_before
Revises: b3_trash_badges_speakers
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_door_open_before"
down_revision = "b3_trash_badges_speakers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("events", sa.Column("open_before_minutes", sa.Integer(), nullable=False, server_default=sa.text("1440")))
    op.alter_column("events", "open_before_minutes", server_default=sa.text("30"))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("events", "open_before_minutes")
