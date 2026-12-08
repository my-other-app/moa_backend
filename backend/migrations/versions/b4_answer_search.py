"""Answer search on the review queue and the guest list (batch 4, 3b).

Two trigram GIN expression indexes, CONCURRENTLY (pg_trgm is already
installed by scale_search_trgm): the lower-cased name, email, phone (and
ticket id) and the values of the answers, as app/core/utils/answer_search.py
writes them. The expressions are copied here as text so this migration
never changes when the app's module does.

Revision ID: b4_answer_search
Revises: b4_review_hold
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_answer_search"
down_revision = "b4_review_hold"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_registration_requests_search_trgm": (
        "registration_requests",
        "lower(coalesce(full_name, '') || ' ' || coalesce(email, '') || ' ' || coalesce(phone, '') || ' ' || "
        "coalesce(jsonb_path_query_array(answers, '$.*')::text, ''))",
    ),
    "ix_registrations_search_trgm": (
        "event_registrations_link",
        "lower(coalesce(full_name, '') || ' ' || coalesce(email, '') || ' ' || coalesce(phone, '') || ' ' || "
        "coalesce(ticket_id, '') || ' ' || coalesce(jsonb_path_query_array(additional_details::jsonb, '$.*')::text, ''))",
    ),
}


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        for name, (table, expr) in INDEXES.items():
            valid = op.get_bind().execute(sa.text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not valid:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {table} USING gin (({expr}) gin_trgm_ops)")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
