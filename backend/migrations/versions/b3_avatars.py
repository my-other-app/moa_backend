"""Avatars: hide and order (batch 3, G16), and people per avatar.

- user_avatars.is_hidden boolean NOT NULL DEFAULT false (a constant default:
  catalogue-only on Postgres 11+, no rewrite), user_avatars.position integer null.
- ix_user_profiles_avatar: user_profiles (avatar_id) WHERE avatar_id IS NOT NULL
  AND NOT is_deleted, CONCURRENTLY (user_profiles is one row per person).

Downgrade drops the index and both columns.

Revision ID: b3_avatars
Revises: b3_thread_case_link
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_avatars"
down_revision = "b3_thread_case_link"
branch_labels = None
depends_on = None

INDEX = "ix_user_profiles_avatar"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("user_avatars", sa.Column("is_hidden", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("user_avatars", sa.Column("position", sa.Integer(), nullable=True))
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON user_profiles (avatar_id) WHERE avatar_id IS NOT NULL AND NOT is_deleted")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    op.drop_column("user_avatars", "position")
    op.drop_column("user_avatars", "is_hidden")
