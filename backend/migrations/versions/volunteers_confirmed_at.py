"""Door volunteers confirm they will be there (club O5): volunteers.confirmed_at.

One nullable column with no default: a catalogue-only change, no table
rewrite; lock_timeout keeps it from queueing behind a long transaction.
Downgrade drops it.

Revision ID: volunteers_confirmed_at
Revises: admin_trusted_devices
"""
import sqlalchemy as sa
from alembic import op

revision = "volunteers_confirmed_at"
down_revision = "admin_trusted_devices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("volunteers", sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("volunteers", "confirmed_at")
