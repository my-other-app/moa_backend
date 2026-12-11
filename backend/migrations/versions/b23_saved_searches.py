"""Batch 23: saved-search alerts (app X5 "Notify me when one is posted").

A new table, `saved_searches`, with its indexes built with it (nothing to
lock): ix_saved_searches_user (user_id, created_at), ix_saved_searches_topics
(GIN on topic_ids) and ix_saved_searches_place (lat, place-only searches).
The FK to users (CASCADE) is added NOT VALID, then validated outside the
transaction.

Revision ID: b23_saved_searches
Revises: b22_admin_asks
"""
import sqlalchemy as sa
from alembic import op

revision = "b23_saved_searches"
down_revision = "b22_admin_asks"
branch_labels = None
depends_on = None

TABLE = """
CREATE TABLE IF NOT EXISTS saved_searches (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id integer NOT NULL,
    q varchar(100),
    topic_ids integer[] NOT NULL DEFAULT '{}'::integer[],
    interest_id integer,
    category_id integer,
    "when" varchar(16) NOT NULL DEFAULT 'any',
    price varchar(8) NOT NULL DEFAULT 'any',
    type varchar(10) NOT NULL DEFAULT 'any',
    lat double precision,
    lng double precision,
    radius_km double precision,
    place varchar(80),
    last_notified_on date,
    last_event_id integer,
    last_notified_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
)
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(TABLE)
    op.execute("CREATE INDEX IF NOT EXISTS ix_saved_searches_user ON saved_searches (user_id, created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_saved_searches_topics ON saved_searches USING gin (topic_ids)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_saved_searches_place ON saved_searches (lat) "
               "WHERE cardinality(topic_ids) = 0 AND lat IS NOT NULL")
    exists = op.get_bind().execute(sa.text("SELECT 1 FROM pg_constraint WHERE conname = 'fk_saved_searches_user'")).scalar()
    if not exists:
        op.execute("ALTER TABLE saved_searches ADD CONSTRAINT fk_saved_searches_user FOREIGN KEY (user_id) "
                   "REFERENCES users (id) ON DELETE CASCADE NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        op.execute("ALTER TABLE saved_searches VALIDATE CONSTRAINT fk_saved_searches_user")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TABLE IF EXISTS saved_searches")
