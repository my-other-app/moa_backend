"""Per-event guidelines with an "I agree" step (batch 4).

- events.guidelines_agreement boolean NOT NULL DEFAULT false (catalogue-only).
- guideline_agreements: a new table (its indexes made with it): event, the
  registration or request, the address, a hash of the text, when.

Revision ID: b4_guidelines
Revises: b4_saved_events
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "b4_guidelines"
down_revision = "b4_saved_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("events", sa.Column("guidelines_agreement", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "guideline_agreements",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("registration_id", UUID(as_uuid=True), sa.ForeignKey("event_registrations_link.id", ondelete="CASCADE"), nullable=True),
        sa.Column("request_id", UUID(as_uuid=True), sa.ForeignKey("registration_requests.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("email", sa.String(100), nullable=False),
        sa.Column("guidelines_hash", sa.String(16), nullable=False),
        sa.Column("agreed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_guideline_agreements_event", "guideline_agreements", ["event_id", "agreed_at", "id"])
    op.create_index("uq_guideline_agreements_registration", "guideline_agreements", ["registration_id"], unique=True,
                    postgresql_where=sa.text("registration_id IS NOT NULL"))
    op.create_index("uq_guideline_agreements_request", "guideline_agreements", ["request_id"], unique=True,
                    postgresql_where=sa.text("request_id IS NOT NULL"))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_table("guideline_agreements")
    op.drop_column("events", "guidelines_agreement")
