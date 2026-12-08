"""Admin Home's week of check-ins (batch 7, H1).

- ix_registrations_attended_on (attended_on) WHERE attended_on IS NOT NULL on
  event_registrations_link, CONCURRENTLY (an INVALID leftover is rebuilt).

Revision ID: b7_overview_ix
Revises: b7_club_balance
"""
import sqlalchemy as sa
from alembic import op

revision = "b7_overview_ix"
down_revision = "b7_club_balance"
branch_labels = None
depends_on = None

IX = "ix_registrations_attended_on"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": IX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {IX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {IX} ON event_registrations_link (attended_on) WHERE attended_on IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {IX}")
