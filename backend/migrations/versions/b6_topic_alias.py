"""Old topic addresses keep working (batch 6, D26).

slug_aliases gains the kind 'topic'. The check constraint is swapped: the new
one is added NOT VALID (no scan under the lock) and validated after, in its
own transaction. Downgrade deletes the topic rows first, so the old check
holds again.

Revision ID: b6_topic_alias
Revises: b6_refund_created_ix
"""
from alembic import op

revision = "b6_topic_alias"
down_revision = "b6_refund_created_ix"
branch_labels = None
depends_on = None

CK = "ck_slug_aliases_kind"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(f"ALTER TABLE slug_aliases DROP CONSTRAINT IF EXISTS {CK}")
    op.execute(f"ALTER TABLE slug_aliases ADD CONSTRAINT {CK} CHECK (kind IN ('club', 'event', 'topic')) NOT VALID")
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE slug_aliases VALIDATE CONSTRAINT {CK}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DELETE FROM slug_aliases WHERE kind = 'topic'")
    op.execute(f"ALTER TABLE slug_aliases DROP CONSTRAINT IF EXISTS {CK}")
    op.execute(f"ALTER TABLE slug_aliases ADD CONSTRAINT {CK} CHECK (kind IN ('club', 'event')) NOT VALID")
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE slug_aliases VALIDATE CONSTRAINT {CK}")
