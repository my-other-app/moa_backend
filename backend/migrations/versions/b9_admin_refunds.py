"""Admin ticket refunds on the platform's Razorpay (batch 9, owner decision
of 8-9 Dec): one refund per drawer request, and an event's refunds by
registration for the admin's event page (E2).

- payment_refunds.client_ref varchar(64) NULL (catalogue only).
- uq_payment_refunds_client_ref (payment_log_id, client_ref) WHERE
  client_ref IS NOT NULL, unique, CONCURRENTLY.
- ix_payment_refunds_registration (registration_id) WHERE registration_id
  IS NOT NULL, CONCURRENTLY.

An INVALID leftover of either index (a build that died) is dropped and built
again.

Revision ID: b9_admin_refunds
Revises: b8_org_short_city
"""
import sqlalchemy as sa
from alembic import op

revision = "b9_admin_refunds"
down_revision = "b8_org_short_city"
branch_labels = None
depends_on = None

INDEXES = (
    ("uq_payment_refunds_client_ref",
     "CREATE UNIQUE INDEX CONCURRENTLY uq_payment_refunds_client_ref ON payment_refunds (payment_log_id, client_ref) "
     "WHERE client_ref IS NOT NULL"),
    ("ix_payment_refunds_registration",
     "CREATE INDEX CONCURRENTLY ix_payment_refunds_registration ON payment_refunds (registration_id) "
     "WHERE registration_id IS NOT NULL"),
)


def _valid(name: str):
    return op.get_bind().execute(sa.text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE payment_refunds ADD COLUMN IF NOT EXISTS client_ref varchar(64)")
    with op.get_context().autocommit_block():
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
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE payment_refunds DROP COLUMN IF EXISTS client_ref")
