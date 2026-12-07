"""The delivery log's order as two indexes, for keyset pages.

An event's delivery log is ticket/certificate sends (deliveries) and message
deliveries (message_deliveries, reached through messages) in one list, sent
newest first with the unsent last. Only deliveries(event_id) and
message_deliveries(message_id) were indexed, so every page sorted the whole
event's history. These two give each half in the log's order, so a keyset
page (app.api.deliveries.service.log, `after`) reads a range of each:

- ix_deliveries_event_log: deliveries (event_id, sent_at DESC NULLS LAST, created_at DESC, id DESC)
- ix_message_deliveries_log: message_deliveries (message_id, sent_at DESC NULLS LAST, created_at DESC, id DESC)

Both tables can be large, so each is built CONCURRENTLY in an autocommit
block; one a failed run left INVALID is dropped and built again. Downgrade
drops them the same way.

Revision ID: scale_delivery_log_ix
Revises: platform_wa_inbox
"""
import sqlalchemy as sa
from alembic import op

revision = "scale_delivery_log_ix"
down_revision = "platform_wa_inbox"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_deliveries_event_log": "deliveries (event_id, sent_at DESC NULLS LAST, created_at DESC, id DESC)",
    "ix_message_deliveries_log": "message_deliveries (message_id, sent_at DESC NULLS LAST, created_at DESC, id DESC)",
}


def _state(name: str):
    """None when there is no such index, else whether it is valid."""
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
