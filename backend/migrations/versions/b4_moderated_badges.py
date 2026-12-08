"""Club list by moderation state; why a badge was given (batch 4 D, D13/D27).

- ix_clubs_moderated (moderation_state, created_at DESC) WHERE
  moderation_state <> 'ok', CONCURRENTLY: the Warned / Blocked filter.
- user_badges / club_badges: reason varchar(300) NULL, awarded_by int NULL
  → users ON DELETE SET NULL (catalogue-only adds; the keys NOT VALID, then
  validated without a write lock).
- ix_user_badges_badge / ix_club_badges_badge (badge_id, awarded_at DESC),
  CONCURRENTLY: a badge's recipients a page at a time, and its counts.

Revision ID: b4_moderated_badges
Revises: b4_report_filters
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_moderated_badges"
down_revision = "b4_report_filters"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_clubs_moderated": "ON clubs (moderation_state, created_at DESC) WHERE moderation_state <> 'ok'",
    "ix_user_badges_badge": "ON user_badges (badge_id, awarded_at DESC)",
    "ix_club_badges_badge": "ON club_badges (badge_id, awarded_at DESC)",
}
TABLES = ("user_badges", "club_badges")


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table in TABLES:
        op.add_column(table, sa.Column("reason", sa.String(300), nullable=True))
        op.add_column(table, sa.Column("awarded_by", sa.Integer(), nullable=True))
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT fk_{table}_awarded_by FOREIGN KEY (awarded_by) "
                   "REFERENCES users (id) ON DELETE SET NULL NOT VALID")
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT fk_{table}_awarded_by")
    with op.get_context().autocommit_block():
        for name, body in INDEXES.items():
            valid = op.get_bind().execute(sa.text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not valid:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} {body}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table in TABLES:
        op.drop_constraint(f"fk_{table}_awarded_by", table, type_="foreignkey")
        op.drop_column(table, "awarded_by")
        op.drop_column(table, "reason")
