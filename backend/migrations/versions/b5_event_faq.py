"""An event's questions and answers (batch 5, item 4).

- New table event_faqs (id, event_id → events.id ON DELETE CASCADE, position,
  question varchar(300), answer text, created_at, updated_at). A new, empty
  table: its foreign key is added NOT VALID and validated at once (nothing to
  scan), and its one index made with the table (no rows, so no lock that
  matters; CONCURRENTLY cannot run on a table made in the same step).
- ix_event_faqs_event_position (event_id, position, id): the event's list in order.

Revision ID: b5_event_faq
Revises: b5_college_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b5_event_faq"
down_revision = "b5_college_ix"
branch_labels = None
depends_on = None

FK = "fk_event_faqs_event"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.create_table(
        "event_faqs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("question", sa.String(300), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.execute(f"ALTER TABLE event_faqs ADD CONSTRAINT {FK} FOREIGN KEY (event_id) REFERENCES events (id) ON DELETE CASCADE NOT VALID")
    op.execute(f"ALTER TABLE event_faqs VALIDATE CONSTRAINT {FK}")
    op.create_index("ix_event_faqs_event_position", "event_faqs", ["event_id", "position", "id"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_table("event_faqs")
