"""Batch 25: the columns behind the website, club, admin and app asks.

- events.entry_point (nullable): which way in ("Gate 2").
- live_updates.title (nullable): an update's heading.
- agenda_items.slides_url, agenda_items.recording_url (nullable): a talk's links.
- leads.value_period (nullable) + ck_leads_value_period (NOT VALID, then
  validated): what value_inr is per (year, month, once).
- ck_lead_activities_kind allows `created` (the lead's first line): the new
  check is added NOT VALID and validated before the old one is dropped.
- ix_support_cases_assignee_open (CONCURRENTLY): "fewest open" assignment.

Every new column is nullable: a catalogue change only, no rewrite.

Revision ID: b25_asks
Revises: b24_referrals
"""
import sqlalchemy as sa
from alembic import op

revision = "b25_asks"
down_revision = "b24_referrals"
branch_labels = None
depends_on = None

COLUMNS = (
    ("events", "entry_point", "varchar(80)"),
    ("live_updates", "title", "varchar(80)"),
    ("leads", "value_period", "varchar(6)"),
    ("agenda_items", "slides_url", "varchar(500)"),
    ("agenda_items", "recording_url", "varchar(500)"),
)

OLD_KINDS = ("call", "meeting", "email", "whatsapp", "note", "file", "stage_change", "system")
NEW_KINDS = OLD_KINDS + ("created",)


def _kinds(kinds) -> str:
    return "kind IN (" + ", ".join(f"'{k}'" for k in kinds) + ")"


CHECKS = (
    ("leads", "ck_leads_value_period", "value_period IS NULL OR value_period IN ('year', 'month', 'once')"),
    ("lead_activities", "ck_lead_activities_kind_b25", _kinds(NEW_KINDS)),
)

INDEXES = (
    ("ix_support_cases_assignee_open", "support_cases (assignee_id) WHERE status IN ('new', 'open', 'waiting')"),
)


def _exists(bind, name: str) -> bool:
    return bool(bind.execute(sa.text("SELECT 1 FROM pg_constraint WHERE conname = :n"), {"n": name}).scalar())


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, column, kind in COLUMNS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {kind}")
    bind = op.get_bind()
    for table, name, expr in CHECKS:
        if not _exists(bind, name):
            op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({expr}) NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for table, name, _ in CHECKS:
            op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")
        # The wider check holds now: the old one goes, and the new one takes its name.
        op.execute("ALTER TABLE lead_activities DROP CONSTRAINT IF EXISTS ck_lead_activities_kind")
        op.execute("ALTER TABLE lead_activities RENAME CONSTRAINT ck_lead_activities_kind_b25 TO ck_lead_activities_kind")
        op.execute("SET lock_timeout = 0")
        for name, body in INDEXES:
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {body}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _ in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    # A lead's first line goes back to the kind it had before.
    op.execute("UPDATE lead_activities SET kind = 'system' WHERE kind = 'created'")
    op.execute("ALTER TABLE lead_activities DROP CONSTRAINT IF EXISTS ck_lead_activities_kind")
    op.execute(f"ALTER TABLE lead_activities ADD CONSTRAINT ck_lead_activities_kind CHECK ({_kinds(OLD_KINDS)})")
    op.execute("ALTER TABLE leads DROP CONSTRAINT IF EXISTS ck_leads_value_period")
    for table, column, _ in reversed(COLUMNS):
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column}")
