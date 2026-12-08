"""Email alerts about new events (batch 5, items 8 and 10).

- New table event_alerts (see app/api/event_alerts/models.py). Its foreign
  keys (users SET NULL, clubs CASCADE, events SET NULL) are added NOT VALID
  and validated (an empty table: nothing to scan). Its indexes are made with
  the table (no rows; CONCURRENTLY cannot run on a table made in the same
  step):
  - uq_event_alerts_live (email, filters_key) WHERE ended_at IS NULL;
  - ix_event_alerts_due (next_run_at, id) WHERE ended_at IS NULL AND next_run_at IS NOT NULL;
  - ix_event_alerts_unconfirmed (created_at) WHERE confirmed_at IS NULL AND ended_at IS NULL;
  - ix_event_alerts_user (user_id, created_at, id) WHERE user_id IS NOT NULL AND ended_at IS NULL.

Revision ID: b5_event_alerts
Revises: b5_venue
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "b5_event_alerts"
down_revision = "b5_venue"
branch_labels = None
depends_on = None

FKS = (
    ("fk_event_alerts_user", "user_id", "users", "SET NULL"),
    ("fk_event_alerts_club", "club_id", "clubs", "CASCADE"),
    ("fk_event_alerts_source_event", "source_event_id", "events", "SET NULL"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.create_table(
        "event_alerts",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("filters", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("filters_key", sa.String(64), nullable=False),
        sa.Column("label", sa.String(120), nullable=True),
        sa.Column("club_id", sa.Integer(), nullable=True),
        sa.Column("source_event_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("confirm_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("watermark", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.String(16), nullable=True),
        sa.CheckConstraint("kind IN ('search', 'club_next')", name="ck_event_alerts_kind"),
    )
    for name, column, table, on_delete in FKS:
        op.execute(f"ALTER TABLE event_alerts ADD CONSTRAINT {name} FOREIGN KEY ({column}) REFERENCES {table} (id) ON DELETE {on_delete} NOT VALID")
        op.execute(f"ALTER TABLE event_alerts VALIDATE CONSTRAINT {name}")
    op.create_index("uq_event_alerts_live", "event_alerts", ["email", "filters_key"], unique=True, postgresql_where=sa.text("ended_at IS NULL"))
    op.create_index("ix_event_alerts_due", "event_alerts", ["next_run_at", "id"], postgresql_where=sa.text("ended_at IS NULL AND next_run_at IS NOT NULL"))
    op.create_index("ix_event_alerts_unconfirmed", "event_alerts", ["created_at"], postgresql_where=sa.text("confirmed_at IS NULL AND ended_at IS NULL"))
    op.create_index("ix_event_alerts_user", "event_alerts", ["user_id", "created_at", "id"], postgresql_where=sa.text("user_id IS NOT NULL AND ended_at IS NULL"))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_table("event_alerts")
