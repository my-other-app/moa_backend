"""Alerts addressed to one admin (batch 4, A: "Ask an owner").

- admin_notifications.for_admin_id int NULL → users.id ON DELETE CASCADE:
  set on an alert only that admin sees (a question from Support to one
  owner); NULL for the shared alerts, as every existing row stays.
  Catalogue-only add; the foreign key is added NOT VALID, then validated
  (every row is NULL, so the scan is quick and takes no write lock).
- ix_admin_notifications_for_admin (for_admin_id, id) WHERE for_admin_id IS
  NOT NULL, CONCURRENTLY: an admin's own addressed alerts.
- ix_users_admin_role (admin_role, id) WHERE user_type = 'admin',
  CONCURRENTLY: the owners list on /admin/ops/me (a handful of rows, not a
  scan of every user).

Revision ID: b4_owner_asks
Revises: b4_data_exports
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_owner_asks"
down_revision = "b4_data_exports"
branch_labels = None
depends_on = None

INDEX = "ix_admin_notifications_for_admin"
ADMINS = "ix_users_admin_role"
FK = "fk_admin_notifications_for_admin"


def _valid(name: str):
    return op.get_bind().execute(sa.text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()


def _create(name: str, ddl: str) -> None:
    valid = _valid(name)
    if valid is False:
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    if not valid:
        op.execute(ddl)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("admin_notifications", sa.Column("for_admin_id", sa.Integer(), nullable=True))
    op.execute(f"ALTER TABLE admin_notifications ADD CONSTRAINT {FK} FOREIGN KEY (for_admin_id) "
               "REFERENCES users (id) ON DELETE CASCADE NOT VALID")
    op.execute(f"ALTER TABLE admin_notifications VALIDATE CONSTRAINT {FK}")
    with op.get_context().autocommit_block():
        _create(INDEX, f"CREATE INDEX CONCURRENTLY {INDEX} ON admin_notifications (for_admin_id, id) "
                       "WHERE for_admin_id IS NOT NULL")
        _create(ADMINS, f"CREATE INDEX CONCURRENTLY {ADMINS} ON users (admin_role, id) WHERE user_type = 'admin'")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {ADMINS}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_constraint(FK, "admin_notifications", type_="foreignkey")
    op.drop_column("admin_notifications", "for_admin_id")
