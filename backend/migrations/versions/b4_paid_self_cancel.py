"""Paid self-cancel (batch 4): a club lets guests give a paid ticket back,
refunded less the gateway's fee through its own Razorpay, until a deadline.

- events.paid_self_cancel boolean NOT NULL DEFAULT false (constant default:
  catalogue-only), events.paid_self_cancel_until timestamptz NULL.

No index: both are read with the event's own row.

Revision ID: b4_paid_self_cancel
Revises: b4_answer_search
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_paid_self_cancel"
down_revision = "b4_answer_search"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("events", sa.Column("paid_self_cancel", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("events", sa.Column("paid_self_cancel_until", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("events", "paid_self_cancel_until")
    op.drop_column("events", "paid_self_cancel")
