"""A private team note on each registration request (batch 6, E2 / G71).

- registration_requests.team_note varchar(1000), team_note_at timestamptz,
  team_note_by_name varchar(120): nullable, catalogue-only adds.

Revision ID: b6_review_team_note
Revises: b6_saved_reply_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_review_team_note"
down_revision = "b6_saved_reply_ix"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("registration_requests", sa.Column("team_note", sa.String(1000), nullable=True))
    op.add_column("registration_requests", sa.Column("team_note_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("registration_requests", sa.Column("team_note_by_name", sa.String(120), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for col in ("team_note_by_name", "team_note_at", "team_note"):
        op.drop_column("registration_requests", col)
