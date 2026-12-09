"""Indexes for the admin's event page "Guests who need a fix" (batch 9, E2).

- ix_registrations_event_bounced (event_id, id) WHERE email_bounced_at IS
  NOT NULL AND NOT is_deleted: an event's bounced guests, by id.
- ix_organizations_name_lower (lower(btrim(name))) WHERE NOT is_deleted and
  ix_organizations_short_name_lower (lower(short_name)) WHERE NOT is_deleted
  AND short_name IS NOT NULL: a college answer looked up against the
  organisations.

All CONCURRENTLY; an INVALID leftover is dropped and built again.

Revision ID: b9_admin_ix
Revises: b9_cert_after_feedback
"""
import sqlalchemy as sa
from alembic import op

revision = "b9_admin_ix"
down_revision = "b9_cert_after_feedback"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_registrations_event_bounced",
     "CREATE INDEX CONCURRENTLY ix_registrations_event_bounced ON event_registrations_link (event_id, id) "
     "WHERE email_bounced_at IS NOT NULL AND NOT is_deleted"),
    ("ix_organizations_name_lower",
     "CREATE INDEX CONCURRENTLY ix_organizations_name_lower ON organizations (lower(btrim(name))) WHERE NOT is_deleted"),
    ("ix_organizations_short_name_lower",
     "CREATE INDEX CONCURRENTLY ix_organizations_short_name_lower ON organizations (lower(short_name)) "
     "WHERE NOT is_deleted AND short_name IS NOT NULL"),
)


def _valid(name: str):
    return op.get_bind().execute(sa.text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for name, ddl in INDEXES:
            valid = _valid(name)
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not valid:
                op.execute(ddl)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _ in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
