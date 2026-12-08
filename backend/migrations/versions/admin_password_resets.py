"""Admin forgot-password links: admin_password_resets.

A new, empty table: one row per emailed link, holding only a SHA-256 of its
secret, when it was made, when it expires (30 minutes), when it was used or
revoked, and the asking address.

Downgrade drops it (any link still out stops working).

Revision ID: admin_password_resets
Revises: admin_security_dates
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "admin_password_resets"
down_revision = "admin_security_dates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_password_resets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("ip_address", sa.String(45), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_admin_password_resets_user_created", "admin_password_resets", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_table("admin_password_resets")
