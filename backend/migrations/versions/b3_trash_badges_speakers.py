"""Trash for badges and speakers (batch 3, G28).

- badge_definitions.deleted_at, deleted_by (FK users SET NULL)
- speaker_profiles.deleted_at, deleted_by (FK users SET NULL), status_before
- ix_badge_definitions_trash, ix_speaker_profiles_trash: (deleted_at DESC, id DESC)
  WHERE deleted_at IS NOT NULL, CONCURRENTLY

Nullable columns with no default: catalogue-only (lock_timeout 3 s); FKs NOT
VALID then validated. Downgrade drops the indexes and the columns (anything
in the Trash is then live again: run a restore or a Delete now first).

Revision ID: b3_trash_badges_speakers
Revises: b3_avatars
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_trash_badges_speakers"
down_revision = "b3_avatars"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_badge_definitions_trash": "badge_definitions (deleted_at DESC, id DESC) WHERE deleted_at IS NOT NULL",
    "ix_speaker_profiles_trash": "speaker_profiles (deleted_at DESC, id DESC) WHERE deleted_at IS NOT NULL",
}


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table in ("badge_definitions", "speaker_profiles"):
        op.add_column(table, sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column("deleted_by", sa.Integer(), nullable=True))
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT fk_{table}_deleted_by FOREIGN KEY (deleted_by) "
                   "REFERENCES users (id) ON DELETE SET NULL NOT VALID")
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT fk_{table}_deleted_by")
    op.add_column("speaker_profiles", sa.Column("status_before", sa.String(8), nullable=True))
    with op.get_context().autocommit_block():
        for name, on in INDEXES.items():
            valid = op.get_bind().execute(sa.text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not valid:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {on}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.drop_column("speaker_profiles", "status_before")
    for table in ("badge_definitions", "speaker_profiles"):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS fk_{table}_deleted_by")
        op.drop_column(table, "deleted_by")
        op.drop_column(table, "deleted_at")
