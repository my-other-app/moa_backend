"""Club balances and the payout run (batch 7, owner decision of 8 Dec).

- club_balance_entries (append-only, trigger), club_balance_open (the run's
  work list) and club_payout_items (append-only): new, empty tables, so their
  indexes are made with them. club_payout_items.payout_id -> club_payouts.id
  is added NOT VALID, then validated.
- club_payouts: status (default 'sent') and origin (default 'manual'),
  constant defaults, so only the catalogue changes; run_on, sent_at, sent_by,
  failed_at, failed_by, failure_reason nullable. paid_on and reference become
  nullable (a due payout has neither); ck_club_payouts_status and
  ck_club_payouts_sent_ref (a sent payout has both) added NOT VALID, then
  validated. sent_by / failed_by -> users NOT VALID, then validated.
- CONCURRENTLY (an INVALID leftover is rebuilt): uq_club_payouts_run,
  ix_club_payouts_created, ix_club_payouts_status_created on club_payouts;
  ix_payment_logs_updated (updated_at, id); ix_club_refunds_processed
  (processed_at, id) WHERE succeeded; ix_payment_fees_fetched.

Downgrade drops all of it. paid_on and reference get NOT NULL back only when
no row lacks them (a run's due payout does): run it before any run, or the
two columns stay nullable.

Revision ID: b7_club_balance
Revises: b6_club_teams
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "b7_club_balance"
down_revision = "b6_club_teams"
branch_labels = None
depends_on = None

FN = """
CREATE OR REPLACE FUNCTION moa_club_balance_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only: % refused (post a correcting entry instead)', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'restrict_violation';
END $$
"""

INDEXES = {
    "uq_club_payouts_run": "CREATE UNIQUE INDEX CONCURRENTLY uq_club_payouts_run ON club_payouts (club_id, run_on) WHERE origin = 'run'",
    "ix_club_payouts_created": "CREATE INDEX CONCURRENTLY ix_club_payouts_created ON club_payouts (created_at, id)",
    "ix_club_payouts_status_created": "CREATE INDEX CONCURRENTLY ix_club_payouts_status_created ON club_payouts (status, created_at, id)",
    "ix_payment_logs_updated": "CREATE INDEX CONCURRENTLY ix_payment_logs_updated ON payment_logs (updated_at, id)",
    "ix_club_refunds_processed": (
        "CREATE INDEX CONCURRENTLY ix_club_refunds_processed ON club_refunds (processed_at, id) WHERE status = 'succeeded'"
    ),
    "ix_payment_fees_fetched": "CREATE INDEX CONCURRENTLY ix_payment_fees_fetched ON payment_fees (fetched_at, razorpay_payment_id)",
}
CHECKS = {
    "ck_club_payouts_status": "status IN ('due', 'sent', 'failed', 'returned')",
    "ck_club_payouts_sent_ref": "status <> 'sent' OR (paid_on IS NOT NULL AND reference IS NOT NULL)",
}
FKS = {
    "fk_club_payouts_sent_by": ("club_payouts", "sent_by", "users (id) ON DELETE SET NULL"),
    "fk_club_payouts_failed_by": ("club_payouts", "failed_by", "users (id) ON DELETE SET NULL"),
    "fk_club_payout_items_payout": ("club_payout_items", "payout_id", "club_payouts (id)"),
}


def _valid(name: str):
    return op.get_bind().execute(sa.text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(FN)
    op.create_table(
        "club_balance_entries",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("entry_key", sa.String(120), nullable=False),
        sa.Column("club_id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("payout_id", sa.Integer(), nullable=True),
        sa.Column("payment_log_id", UUID(as_uuid=True), nullable=True),
        sa.Column("razorpay_payment_id", sa.String(64), nullable=True),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("source_id", sa.String(80), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("note", sa.String(200), nullable=True),
        sa.UniqueConstraint("entry_key", name="club_balance_entries_entry_key_key"),
    )
    op.create_index("ix_club_balance_entries_club", "club_balance_entries", ["club_id", "id"])
    op.create_index("ix_club_balance_entries_event", "club_balance_entries", ["event_id"], postgresql_where=sa.text("event_id IS NOT NULL"))
    op.create_index("ix_club_balance_entries_payout", "club_balance_entries", ["payout_id"], postgresql_where=sa.text("payout_id IS NOT NULL"))
    op.create_index("ix_club_balance_entries_payment", "club_balance_entries", ["razorpay_payment_id"],
                    postgresql_where=sa.text("razorpay_payment_id IS NOT NULL"))
    op.create_table(
        "club_balance_open",
        sa.Column("entry_id", sa.BigInteger(), sa.ForeignKey("club_balance_entries.id"), primary_key=True),
        sa.Column("club_id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=True),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_club_balance_open_club", "club_balance_open", ["club_id"])
    op.create_index("ix_club_balance_open_event", "club_balance_open", ["event_id"], postgresql_where=sa.text("event_id IS NOT NULL"))
    op.create_table(
        "club_payout_items",
        sa.Column("entry_id", sa.BigInteger(), sa.ForeignKey("club_balance_entries.id"), primary_key=True),
        sa.Column("payout_id", sa.Integer(), nullable=False),
    )
    op.create_index("ix_club_payout_items_payout", "club_payout_items", ["payout_id"])
    for table in ("club_balance_entries", "club_payout_items"):
        op.execute(f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION moa_club_balance_append_only()")
        op.execute(f"CREATE TRIGGER trg_{table}_no_truncate BEFORE TRUNCATE ON {table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION moa_club_balance_append_only()")

    op.add_column("club_payouts", sa.Column("status", sa.String(12), nullable=False, server_default="sent"))
    op.add_column("club_payouts", sa.Column("origin", sa.String(8), nullable=False, server_default="manual"))
    op.add_column("club_payouts", sa.Column("run_on", sa.Date(), nullable=True))
    op.add_column("club_payouts", sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("club_payouts", sa.Column("sent_by", sa.Integer(), nullable=True))
    op.add_column("club_payouts", sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("club_payouts", sa.Column("failed_by", sa.Integer(), nullable=True))
    op.add_column("club_payouts", sa.Column("failure_reason", sa.String(300), nullable=True))
    op.alter_column("club_payouts", "paid_on", existing_type=sa.Date(), nullable=True)
    op.alter_column("club_payouts", "reference", existing_type=sa.String(120), nullable=True)
    for name, check in CHECKS.items():
        op.execute(f"ALTER TABLE club_payouts ADD CONSTRAINT {name} CHECK ({check}) NOT VALID")
    for name, (table, column, target) in FKS.items():
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column}) REFERENCES {target} NOT VALID")
    with op.get_context().autocommit_block():
        for name in CHECKS:
            op.execute(f"ALTER TABLE club_payouts VALIDATE CONSTRAINT {name}")
        for name, (table, _, _) in FKS.items():
            op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")
        for name, sql in INDEXES.items():
            valid = _valid(name)
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not valid:
                op.execute(sql)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_table("club_payout_items")
    op.drop_table("club_balance_open")
    op.drop_table("club_balance_entries")
    op.execute("DROP FUNCTION IF EXISTS moa_club_balance_append_only()")
    for name in ("fk_club_payouts_sent_by", "fk_club_payouts_failed_by"):
        op.execute(f"ALTER TABLE club_payouts DROP CONSTRAINT IF EXISTS {name}")
    for name in CHECKS:
        op.execute(f"ALTER TABLE club_payouts DROP CONSTRAINT IF EXISTS {name}")
    for column in ("failure_reason", "failed_by", "failed_at", "sent_by", "sent_at", "run_on", "origin", "status"):
        op.drop_column("club_payouts", column)
    bind = op.get_bind()
    if not bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM club_payouts WHERE paid_on IS NULL OR reference IS NULL)")).scalar():
        op.alter_column("club_payouts", "paid_on", existing_type=sa.Date(), nullable=False)
        op.alter_column("club_payouts", "reference", existing_type=sa.String(120), nullable=False)
