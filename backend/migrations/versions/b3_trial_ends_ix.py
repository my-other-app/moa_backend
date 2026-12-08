"""Sales' "trials ending" (batch 3): two partial indexes on club_subscriptions,
built CONCURRENTLY (an INVALID leftover from a failed run is rebuilt).

- ix_club_subscriptions_trial_ends (trial_ends_at) WHERE trial_ends_at IS NOT NULL AND NOT is_deleted
- ix_club_subscriptions_ent_trial_ends (enterprise_trial_ends_at) WHERE enterprise_trial_ends_at IS NOT NULL AND NOT is_deleted

Downgrade drops both.

Revision ID: b3_trial_ends_ix
Revises: b3_door_shut_default
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_trial_ends_ix"
down_revision = "b3_door_shut_default"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_club_subscriptions_trial_ends":
        "ON club_subscriptions (trial_ends_at) WHERE trial_ends_at IS NOT NULL AND NOT is_deleted",
    "ix_club_subscriptions_ent_trial_ends":
        "ON club_subscriptions (enterprise_trial_ends_at) WHERE enterprise_trial_ends_at IS NOT NULL AND NOT is_deleted",
}


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, body in INDEXES.items():
            valid = op.get_bind().execute(sa.text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not valid:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} {body}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
