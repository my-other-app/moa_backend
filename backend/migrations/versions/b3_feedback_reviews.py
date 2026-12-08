"""Feedback reviews a club shows on its page (batch 3).

feedback_responses gains show_on_club_page boolean NOT NULL DEFAULT false
(constant default: catalogue-only, no rewrite), shown_key varchar(40),
shown_at timestamptz; and ix_feedback_responses_shown (survey_id, shown_at)
WHERE show_on_club_page, CONCURRENTLY (an INVALID leftover is rebuilt).
Choice questions and session links live in the survey's JSON: no change.

Downgrade drops the index and the three columns.

Revision ID: b3_feedback_reviews
Revises: b3_trial_ends_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_feedback_reviews"
down_revision = "b3_trial_ends_ix"
branch_labels = None
depends_on = None

INDEX = "ix_feedback_responses_shown"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("feedback_responses", sa.Column("show_on_club_page", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("feedback_responses", sa.Column("shown_key", sa.String(40), nullable=True))
    op.add_column("feedback_responses", sa.Column("shown_at", sa.DateTime(timezone=True), nullable=True))
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON feedback_responses (survey_id, shown_at) WHERE show_on_club_page")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("feedback_responses", "shown_at")
    op.drop_column("feedback_responses", "shown_key")
    op.drop_column("feedback_responses", "show_on_club_page")
