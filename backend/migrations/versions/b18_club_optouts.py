"""Batch 18 (owner decisions 10 Dec): club email opt-outs and the payout notice.

- club_email_optouts: one row per person (an email address, kept as its
  SHA-256, never in clear) per club that unsubscribed from the club's
  marketing-style emails (app/api/club_optouts). Unique (club_id,
  email_hash): the send's check is one keyed read, and a second click does
  nothing. ix_club_email_optouts_event (event_id, created_at): the after-
  event page's count. A new table, so its indexes are built with it; its two
  foreign keys are added NOT VALID, then validated outside the transaction
  (the table is empty).
- club_payouts.notify (varchar(8), null) and notified_at (timestamptz, null):
  how the club was told of the payout ("email"), and when. Nullable, no
  default: no table rewrite.

Revision ID: b18_club_optouts
Revises: b16_admin_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b18_club_optouts"
down_revision = "b16_admin_ix"
branch_labels = None
depends_on = None

FKS = (
    ("fk_club_email_optouts_club", "club_id", "clubs (id) ON DELETE CASCADE"),
    ("fk_club_email_optouts_event", "event_id", "events (id) ON DELETE SET NULL"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE club_payouts ADD COLUMN IF NOT EXISTS notify varchar(8)")
    op.execute("ALTER TABLE club_payouts ADD COLUMN IF NOT EXISTS notified_at timestamptz")
    op.execute(
        "CREATE TABLE IF NOT EXISTS club_email_optouts ("
        " id bigserial PRIMARY KEY,"
        " club_id integer NOT NULL,"
        " email_hash varchar(64) NOT NULL,"
        " event_id integer,"
        " message_id uuid,"
        " source varchar(12) NOT NULL DEFAULT 'link',"
        " created_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_club_email_optouts_person ON club_email_optouts (club_id, email_hash)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_club_email_optouts_event ON club_email_optouts (event_id, created_at) WHERE event_id IS NOT NULL")
    bind = op.get_bind()
    for name, col, ref in FKS:
        exists = bind.execute(sa.text(
            "SELECT 1 FROM pg_constraint WHERE conname = :n AND conrelid = 'club_email_optouts'::regclass"), {"n": name}).scalar()
        if not exists:
            op.execute(f"ALTER TABLE club_email_optouts ADD CONSTRAINT {name} FOREIGN KEY ({col}) REFERENCES {ref} NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for name, _col, _ref in FKS:
            op.execute(f"ALTER TABLE club_email_optouts VALIDATE CONSTRAINT {name}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TABLE IF EXISTS club_email_optouts")
    op.execute("ALTER TABLE club_payouts DROP COLUMN IF EXISTS notified_at")
    op.execute("ALTER TABLE club_payouts DROP COLUMN IF EXISTS notify")
