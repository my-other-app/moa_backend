"""Saved events (batch 4): a person's events saved for later.

A new table, so its indexes are made with it (nothing to lock): primary key
(user_id, event_id), ix_saved_events_user_saved (user_id, saved_at,
event_id) for the newest-first keyset list, ix_saved_events_event for the
event's cascade. Foreign keys ON DELETE CASCADE to users and events.

Revision ID: b4_saved_events
Revises: b4_paid_self_cancel
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_saved_events"
down_revision = "b4_paid_self_cancel"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.create_table(
        "saved_events",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("events.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_saved_events_user_saved", "saved_events", ["user_id", "saved_at", "event_id"])
    op.create_index("ix_saved_events_event", "saved_events", ["event_id"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_table("saved_events")
