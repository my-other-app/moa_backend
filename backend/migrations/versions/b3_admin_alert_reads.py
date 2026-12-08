"""Per-admin bell (batch 3, G4): admin_alert_state, admin_alert_reads, and a
created_at index on admin_notifications.

Two new, empty tables. ix_admin_notifications_created is built CONCURRENTLY
(the alerts table is small, but it is written by webhooks). Downgrade drops
all three; the shared read state (admin_notifications.read_at) is untouched
either way.

Revision ID: b3_admin_alert_reads
Revises: b3_delivery_health_ix
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b3_admin_alert_reads"
down_revision = "b3_delivery_health_ix"
branch_labels = None
depends_on = None

INDEX = "ix_admin_notifications_created"


def upgrade() -> None:
    op.create_table(
        "admin_alert_state",
        sa.Column("admin_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("read_through_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("muted_kinds", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_table(
        "admin_alert_reads",
        sa.Column("admin_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("alert_id", sa.Integer(), sa.ForeignKey("admin_notifications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("admin_id", "alert_id", name="pk_admin_alert_reads"),
    )
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON admin_notifications (created_at)")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    op.drop_table("admin_alert_reads")
    op.drop_table("admin_alert_state")
