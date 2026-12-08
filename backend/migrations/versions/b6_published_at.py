"""When each event was first published (batch 6, A1).

- events.published_at timestamptz, nullable: a catalogue-only add.
- trg_events_published_at (BEFORE INSERT OR UPDATE OF status): the first
  write giving an event a status other than draft stamps now(); never moved
  after (app/api/events/models.py PUBLISHED_AT_SQL, the same text).
- Backfill: every event not a draft gets its created_at, in batches of
  5,000 ids that each commit (no long lock on the hot table). The update
  touches only published_at, so neither the search outbox nor the geocell
  trigger fires; Meilisearch documents are rebuilt by DOC_VERSION 2.
- ix_events_club_published (club_id, published_at, id) and
  ix_events_shown_published (published_at, id), CONCURRENTLY, after the
  backfill. ix_events_club_created (batch 5, Following feed by created_at)
  is dropped CONCURRENTLY: nothing reads by it any more.

Revision ID: b6_published_at
Revises: b5_reschedule
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_published_at"
down_revision = "b5_reschedule"
branch_labels = None
depends_on = None

STATES = "('published', 'live', 'closed', 'archived')"
INDEXES = {
    "ix_events_club_published": f"ON events (club_id, published_at, id) WHERE NOT is_deleted AND status IN {STATES}",
    "ix_events_shown_published": "ON events (published_at, id) WHERE NOT is_deleted AND status IN ('published', 'live')",
}
OLD = ("ix_events_club_created", f"ON events (club_id, created_at, id) WHERE NOT is_deleted AND status IN {STATES}")

FUNCTION = """
CREATE OR REPLACE FUNCTION moa_events_published_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.published_at IS NULL AND NEW.status IS DISTINCT FROM 'draft' THEN
    NEW.published_at := now();
  END IF;
  RETURN NEW;
END $$
"""
TRIGGER = """
CREATE TRIGGER trg_events_published_at BEFORE INSERT OR UPDATE OF status ON events
FOR EACH ROW EXECUTE FUNCTION moa_events_published_at()
"""


def _make(name: str, body: str) -> None:
    valid = op.get_bind().execute(sa.text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()
    if valid is False:
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    if not valid:
        op.execute(f"CREATE INDEX CONCURRENTLY {name} {body}")


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("events", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(FUNCTION)
    op.execute("DROP TRIGGER IF EXISTS trg_events_published_at ON events")
    op.execute(TRIGGER)
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        top = bind.execute(sa.text("SELECT coalesce(max(id), 0) FROM events")).scalar()
        start = 0
        while start < top:
            bind.execute(sa.text(
                "UPDATE events SET published_at = created_at "
                "WHERE id > :a AND id <= :b AND published_at IS NULL AND status <> 'draft'"
            ), {"a": start, "b": start + 5000})
            start += 5000
        for name, body in INDEXES.items():
            _make(name, body)
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {OLD[0]}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        _make(*OLD)
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TRIGGER IF EXISTS trg_events_published_at ON events")
    op.execute("DROP FUNCTION IF EXISTS moa_events_published_at()")
    op.drop_column("events", "published_at")
