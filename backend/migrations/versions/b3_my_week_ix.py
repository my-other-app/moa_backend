"""My day's week figures (batch 3, G5): indexes led by the admin.

- ix_support_cases_assignee_resolved: support_cases (assignee_id, resolved_at) WHERE resolved_at IS NOT NULL
- ix_support_cases_assignee_first_reply: support_cases (assignee_id, first_replied_at) WHERE first_replied_at IS NOT NULL
- ix_follow_ups_owner_due: follow_ups (owner_id, due_at)
- ix_lead_activities_author_stage: lead_activities (author_id, occurred_at) WHERE kind = 'stage_change'

CONCURRENTLY in an autocommit block (an INVALID leftover rebuilt); downgrade drops them.

Revision ID: b3_my_week_ix
Revises: b3_admin_alert_reads
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_my_week_ix"
down_revision = "b3_admin_alert_reads"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_support_cases_assignee_resolved": "support_cases (assignee_id, resolved_at) WHERE resolved_at IS NOT NULL",
    "ix_support_cases_assignee_first_reply": "support_cases (assignee_id, first_replied_at) WHERE first_replied_at IS NOT NULL",
    "ix_follow_ups_owner_due": "follow_ups (owner_id, due_at)",
    "ix_lead_activities_author_stage": "lead_activities (author_id, occurred_at) WHERE kind = 'stage_change'",
}


def _state(name: str):
    row = op.get_bind().execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND c.relnamespace = current_schema()::regnamespace"
        ),
        {"name": name},
    ).first()
    return None if row is None else bool(row[0])


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, on in INDEXES.items():
            state = _state(name)
            if state is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not state:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {on}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
