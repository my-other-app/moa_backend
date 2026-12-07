"""The contact book (past guests): an index by club and event, and trigram search.

GET /contacts groups the club's archived contacts by event on every page and
searches them with ILIKE '%x%'; only archived_contacts(club_id) and
(event_id) were indexed.

- ix_archived_contacts_club_event: archived_contacts (club_id, event_id)
- ix_archived_contacts_name_trgm: archived_contacts USING gin (name gin_trgm_ops)
- ix_archived_contacts_email_trgm: archived_contacts USING gin (email gin_trgm_ops)

pg_trgm IF NOT EXISTS; each index built CONCURRENTLY in an autocommit block
(one left INVALID is rebuilt). Downgrade drops the three.

Revision ID: scale_contacts_ix
Revises: scale_search_trgm
"""
import sqlalchemy as sa
from alembic import op

revision = "scale_contacts_ix"
down_revision = "scale_search_trgm"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_archived_contacts_club_event": "archived_contacts (club_id, event_id)",
    "ix_archived_contacts_name_trgm": "archived_contacts USING gin (name gin_trgm_ops)",
    "ix_archived_contacts_email_trgm": "archived_contacts USING gin (email gin_trgm_ops)",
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
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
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
