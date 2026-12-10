"""Batch 19: the daily follower digest and the home page's online count.

- follower_digests: one row per person per day (Asia/Kolkata) that a digest
  was written for (app/api/follower_digest). Unique (user_id, day): the
  digest is idempotent per person per day, and the person's latest row
  (their last digest's window_end) is one keyed read on it. A new table, so
  its index is built with it; its foreign key is added NOT VALID, then
  validated outside the transaction.
- ix_club_users_link_following (club_id, user_id) WHERE is_following AND
  NOT is_deleted: a club's followers a page at a time by user id (the
  digest's planner). CONCURRENTLY.
- ix_events_shown_online (event_datetime, id) WHERE shown AND is_online:
  the home page's stats.online_upcoming, an index-only range count.
  CONCURRENTLY.

An INVALID index left by a failed concurrent build is dropped and rebuilt.

Revision ID: b19_follower_digest
Revises: b18_club_optouts
"""
import sqlalchemy as sa
from alembic import op

revision = "b19_follower_digest"
down_revision = "b18_club_optouts"
branch_labels = None
depends_on = None

FK = ("fk_follower_digests_user", "user_id", "users (id) ON DELETE CASCADE")

INDEXES = {
    "ix_club_users_link_following": "club_users_link (club_id, user_id) WHERE is_following AND NOT is_deleted",
    "ix_events_shown_online": "events (event_datetime, id) WHERE NOT is_deleted AND status IN ('published', 'live') AND is_online",
}


def _state(name: str):
    row = op.get_bind().execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND c.relnamespace = current_schema()::regnamespace"
        ),
        {"name": name},
    ).first()
    return None if row is None else bool(row[0])


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(
        "CREATE TABLE IF NOT EXISTS follower_digests ("
        " id bigserial PRIMARY KEY,"
        " user_id integer NOT NULL,"
        " day date NOT NULL,"
        " window_start timestamptz,"
        " window_end timestamptz NOT NULL,"
        " clubs jsonb NOT NULL DEFAULT '[]'::jsonb,"
        " status varchar(10) NOT NULL DEFAULT 'pending',"
        " error varchar(300),"
        " claimed_at timestamptz,"
        " sent_at timestamptz,"
        " created_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_follower_digests_person_day ON follower_digests (user_id, day)")
    name, col, ref = FK
    exists = op.get_bind().execute(sa.text(
        "SELECT 1 FROM pg_constraint WHERE conname = :n AND conrelid = 'follower_digests'::regclass"), {"n": name}).scalar()
    if not exists:
        op.execute(f"ALTER TABLE follower_digests ADD CONSTRAINT {name} FOREIGN KEY ({col}) REFERENCES {ref} NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        op.execute(f"ALTER TABLE follower_digests VALIDATE CONSTRAINT {name}")
        op.execute("SET lock_timeout = 0")
        for ix, on in INDEXES.items():
            state = _state(ix)
            if state is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {ix}")
            if not state:
                op.execute(f"CREATE INDEX CONCURRENTLY {ix} ON {on}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for ix in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {ix}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TABLE IF EXISTS follower_digests")
