"""Messages to the review queue (batch 4): a delivery is for a registration
or for a registration request.

- message_deliveries.registration_id DROP NOT NULL (catalogue-only);
- message_deliveries.request_id uuid NULL, FK registration_requests ON DELETE
  CASCADE, added NOT VALID then VALIDATEd (the column is all NULL);
- ck_message_deliveries_one_recipient: num_nonnulls(registration_id,
  request_id) = 1, NOT VALID then VALIDATE (a scan under SHARE UPDATE
  EXCLUSIVE: reads and writes go on);
- uq_message_deliveries_message_request_channel (message_id, request_id,
  channel) WHERE request_id IS NOT NULL, unique, CONCURRENTLY.

Downgrade deletes the request rows (they cannot stand without a
registration), drops the index, the check and the column, and sets
registration_id NOT NULL again.

Revision ID: b4_review_deliveries
Revises: b3_clubs_org_ix
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "b4_review_deliveries"
down_revision = "b3_clubs_org_ix"
branch_labels = None
depends_on = None

INDEX = "uq_message_deliveries_message_request_channel"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.alter_column("message_deliveries", "registration_id", nullable=True)
    op.add_column("message_deliveries", sa.Column("request_id", UUID(as_uuid=True), nullable=True))
    op.execute("ALTER TABLE message_deliveries ADD CONSTRAINT message_deliveries_request_id_fkey FOREIGN KEY (request_id) "
               "REFERENCES registration_requests (id) ON DELETE CASCADE NOT VALID")
    op.execute("ALTER TABLE message_deliveries ADD CONSTRAINT ck_message_deliveries_one_recipient "
               "CHECK (num_nonnulls(registration_id, request_id) = 1) NOT VALID")
    op.execute("ALTER TABLE message_deliveries VALIDATE CONSTRAINT message_deliveries_request_id_fkey")
    op.execute("ALTER TABLE message_deliveries VALIDATE CONSTRAINT ck_message_deliveries_one_recipient")
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE UNIQUE INDEX CONCURRENTLY {INDEX} ON message_deliveries (message_id, request_id, channel) "
                       "WHERE request_id IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DELETE FROM message_deliveries WHERE request_id IS NOT NULL")
    op.execute("ALTER TABLE message_deliveries DROP CONSTRAINT IF EXISTS ck_message_deliveries_one_recipient")
    op.drop_column("message_deliveries", "request_id")
    op.alter_column("message_deliveries", "registration_id", nullable=False)
