"""Home's "what needs you" (batch 3, G1): the unread mail and WhatsApp queues.

- ix_platform_mail_threads_unread: platform_mail_threads (last_message_at)
  WHERE folder = 'inbox' AND unread_count > 0
- ix_platform_wa_conversations_unread: platform_wa_conversations
  (last_inbound_at) WHERE unread_count > 0 AND opted_out_at IS NULL

Both partial (only what is waiting), built CONCURRENTLY in an autocommit
block (one left INVALID is rebuilt). Downgrade drops them the same way.

Revision ID: b3_queue_ix
Revises: admin_password_resets
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_queue_ix"
down_revision = "admin_password_resets"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_platform_mail_threads_unread":
        "platform_mail_threads (last_message_at) WHERE folder = 'inbox' AND unread_count > 0",
    "ix_platform_wa_conversations_unread":
        "platform_wa_conversations (last_inbound_at) WHERE unread_count > 0 AND opted_out_at IS NULL",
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
