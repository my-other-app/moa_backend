"""Batch 23 remainder: the columns behind the last admin and app asks.

- speaker_profiles.pronoun (nullable) + ck_speaker_profiles_pronoun (NOT
  VALID, then validated): SPD1's "Claimed her profile".
- user_profiles.study_year (nullable smallint): the app's year of study.
- organizations.lat, organizations.lng (nullable): admin-set place.
- ix_notification_settings_platform_off (CONCURRENTLY): O1's "turned off
  this month".

Every new column is nullable: a catalogue change only, no rewrite.

Revision ID: b23_remainder
Revises: b23_saved_searches
"""
import sqlalchemy as sa
from alembic import op

revision = "b23_remainder"
down_revision = "b23_saved_searches"
branch_labels = None
depends_on = None

COLUMNS = (
    ("speaker_profiles", "pronoun", "varchar(5)"),
    ("user_profiles", "study_year", "smallint"),
    ("organizations", "lat", "double precision"),
    ("organizations", "lng", "double precision"),
)

CHECKS = (
    ("speaker_profiles", "ck_speaker_profiles_pronoun", "pronoun IS NULL OR pronoun IN ('her', 'his', 'their')"),
)

INDEXES = (
    ("ix_notification_settings_platform_off", "notification_settings (updated_at) WHERE platform = false"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, column, kind in COLUMNS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {kind}")
    bind = op.get_bind()
    for table, name, expr in CHECKS:
        exists = bind.execute(sa.text("SELECT 1 FROM pg_constraint WHERE conname = :n"), {"n": name}).scalar()
        if not exists:
            op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({expr}) NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for table, name, _ in CHECKS:
            op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")
        op.execute("SET lock_timeout = 0")
        for name, body in INDEXES:
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {body}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _ in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, name, _ in CHECKS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    for table, column, _ in reversed(COLUMNS):
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column}")
