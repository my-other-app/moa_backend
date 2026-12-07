"""A person's certificates, newest first: an index for GET /me/certificates.

- ix_registrations_user_certificates: event_registrations_link (user_id,
  certificate_issued_at DESC, id DESC) WHERE NOT is_deleted AND
  certificate_issued_at IS NOT NULL. Small (issued certificates only), built
  CONCURRENTLY in an autocommit block (one left INVALID is rebuilt).

Downgrade drops it the same way.

Revision ID: scale_my_certificates_ix
Revises: scale_contacts_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "scale_my_certificates_ix"
down_revision = "scale_contacts_ix"
branch_labels = None
depends_on = None

INDEX = "ix_registrations_user_certificates"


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
        state = _state(INDEX)
        if state is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not state:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON event_registrations_link (user_id, certificate_issued_at DESC, id DESC) "
                "WHERE NOT is_deleted AND certificate_issued_at IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
