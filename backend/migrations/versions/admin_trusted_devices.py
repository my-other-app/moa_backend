"""Trusted computers for admin two-factor (O4): admin_trusted_devices.

A new, empty table (no lock on anything that exists): one row per computer an
admin trusted for 30 days, holding only a SHA-256 of the cookie's token, a
keyed stamp of the credentials it was trusted under, created / last used /
user agent / address, expiry and revocation.

Downgrade drops the table (every trusted computer then asks for the code again).

Revision ID: admin_trusted_devices
Revises: admin_roles_finance_content
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "admin_trusted_devices"
down_revision = "admin_roles_finance_content"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_trusted_devices",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("credential_stamp", sa.String(64), nullable=False),
        sa.Column("user_agent", sa.String(255), nullable=True),
        sa.Column("ip_address", sa.String(45), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(40), nullable=True),
    )
    op.create_index("ix_admin_trusted_devices_user_live", "admin_trusted_devices", ["user_id"],
                    postgresql_where=sa.text("revoked_at IS NULL"))
    op.create_index("ix_admin_trusted_devices_expires", "admin_trusted_devices", ["expires_at"])


def downgrade() -> None:
    op.drop_table("admin_trusted_devices")
