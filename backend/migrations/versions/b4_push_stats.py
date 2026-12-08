"""Push to everyone: opens and turn-offs per push (batch 4 B, D30).

- notification_broadcasts.reach int NULL: what an admin's push reached when
  sent. Catalogue-only add.
- notification_broadcast_states.opened_at, turned_off_at timestamptz NULL:
  each person counted once per push. Catalogue-only adds.
- push_stats (broadcast_id → notification_broadcasts ON DELETE CASCADE,
  shard smallint, opened int, turned_off int; PK both): the counters, in a
  few rows per push. A new table, so its keys come with it.

Revision ID: b4_push_stats
Revises: b4_owner_asks
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "b4_push_stats"
down_revision = "b4_owner_asks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("notification_broadcasts", sa.Column("reach", sa.Integer(), nullable=True))
    op.add_column("notification_broadcast_states", sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("notification_broadcast_states", sa.Column("turned_off_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "push_stats",
        sa.Column("broadcast_id", UUID(as_uuid=True),
                  sa.ForeignKey("notification_broadcasts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("shard", sa.SmallInteger(), nullable=False),
        sa.Column("opened", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("turned_off", sa.Integer(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("broadcast_id", "shard", name="push_stats_pkey"),
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_table("push_stats")
    op.drop_column("notification_broadcast_states", "turned_off_at")
    op.drop_column("notification_broadcast_states", "opened_at")
    op.drop_column("notification_broadcasts", "reach")
