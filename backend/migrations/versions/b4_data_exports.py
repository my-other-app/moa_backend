"""“Download my data” (batch 4): a person's own export requests.

A new table (its indexes made with it): data_exports (user, status,
requested/ready/expires, the bucket key, rows, size, error); ix (user_id,
requested_at); one pending per person (unique partial); a status check.

Revision ID: b4_data_exports
Revises: b4_leaderboard_hidden
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "b4_data_exports"
down_revision = "b4_leaderboard_hidden"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.create_table(
        "data_exports",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("storage_key", sa.String(200), nullable=True),
        sa.Column("rows", sa.Integer(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("error", sa.String(200), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'ready', 'failed', 'expired')", name="ck_data_exports_status"),
    )
    op.create_index("ix_data_exports_user", "data_exports", ["user_id", "requested_at"])
    op.create_index("uq_data_exports_user_pending", "data_exports", ["user_id"], unique=True,
                    postgresql_where=sa.text("status = 'pending'"))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_table("data_exports")
