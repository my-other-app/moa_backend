"""An organisation's clubs (batch 3, D16): ix_clubs_org (org_id) WHERE
org_id IS NOT NULL AND NOT is_deleted, CONCURRENTLY (an INVALID leftover is
rebuilt). Also serves moa_org_listed's UPDATE ... WHERE org_id = ...

Revision ID: b3_clubs_org_ix
Revises: b3_moderation
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_clubs_org_ix"
down_revision = "b3_moderation"
branch_labels = None
depends_on = None

INDEX = "ix_clubs_org"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON clubs (org_id) WHERE org_id IS NOT NULL AND NOT is_deleted")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
