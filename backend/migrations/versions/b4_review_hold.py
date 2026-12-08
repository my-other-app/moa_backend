"""Decide, then send (batch 4): review decisions kept until the club sends them.

- events.hold_review_outcomes boolean NOT NULL DEFAULT false (a constant
  default: catalogue-only on PG 11+). Existing events keep sending at once;
  new ones are made with it on by the app.
- registration_requests.decision varchar(16), decision_note varchar(300),
  decision_at timestamptz, decision_by_name varchar(120), all NULL.
- ck_registration_requests_decision, NOT VALID then VALIDATE.
- ix_registration_requests_unsent (event_id, submitted_at, id) WHERE
  status = 'pending' AND decision IS NOT NULL, CONCURRENTLY.

Downgrade drops them (decisions not sent are lost: they were never told).

Revision ID: b4_review_hold
Revises: b4_payment_parts
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_review_hold"
down_revision = "b4_payment_parts"
branch_labels = None
depends_on = None

INDEX = "ix_registration_requests_unsent"

def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("events", sa.Column("hold_review_outcomes", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("registration_requests", sa.Column("decision", sa.String(16), nullable=True))
    op.add_column("registration_requests", sa.Column("decision_note", sa.String(300), nullable=True))
    op.add_column("registration_requests", sa.Column("decision_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("registration_requests", sa.Column("decision_by_name", sa.String(120), nullable=True))
    op.execute("ALTER TABLE registration_requests ADD CONSTRAINT ck_registration_requests_decision "
               "CHECK (decision IS NULL OR decision IN ('approve', 'decline', 'decline_quiet')) NOT VALID")
    op.execute("ALTER TABLE registration_requests VALIDATE CONSTRAINT ck_registration_requests_decision")
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON registration_requests (event_id, submitted_at, id) "
                       "WHERE status = 'pending' AND decision IS NOT NULL")

def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE registration_requests DROP CONSTRAINT IF EXISTS ck_registration_requests_decision")
    for col in ("decision_by_name", "decision_at", "decision_note", "decision"):
        op.drop_column("registration_requests", col)
    op.drop_column("events", "hold_review_outcomes")
