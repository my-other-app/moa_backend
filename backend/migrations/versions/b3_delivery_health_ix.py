"""Delivery health (batch 3, G2/G18): email outcomes over a window.

- ix_deliveries_email_created: deliveries (created_at) INCLUDE (status, outcome) WHERE channel = 'email'
- ix_message_deliveries_email_created: message_deliveries (same)

Home's health panel (24 hours) and Delivery health (7 days) count a window
of rows from these alone (index-only), never the history. Built
CONCURRENTLY in an autocommit block (one left INVALID is rebuilt); these are
the two biggest new indexes of the batch. Downgrade drops them.

Revision ID: b3_delivery_health_ix
Revises: b3_queue_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_delivery_health_ix"
down_revision = "b3_queue_ix"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_deliveries_email_created": "deliveries (created_at) INCLUDE (status, outcome) WHERE channel = 'email'",
    "ix_message_deliveries_email_created": "message_deliveries (created_at) INCLUDE (status, outcome) WHERE channel = 'email'",
}


def _state(name: str):
    row = op.get_bind().execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND c.relnamespace = current_schema()::regnamespace"
        ),
        {"name": name},
    ).first()
    return None if row is None else bool(row[0])


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, on in INDEXES.items():
            state = _state(name)
            if state is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not state:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {on}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
