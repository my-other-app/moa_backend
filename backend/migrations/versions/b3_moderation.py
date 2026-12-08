"""Moderation (batch 3): hold reported posts while checking, club states,
paused pushes, events hidden from discovery.

- club_threads.held_at, thread_comments.held_at (nullable timestamptz).
- clubs.moderation_state varchar(10) NOT NULL DEFAULT 'ok' (constant
  default: no rewrite), moderation_note, moderation_at, pushes_paused_until,
  pushes_note; moa_club_listed() now also needs moderation_state <> 'blocked',
  and trg_clubs_listed fires on a change of it (recreated in the same
  transaction). No club is blocked yet, so `listed` is unchanged everywhere.
- events.hidden_from_discovery boolean NOT NULL DEFAULT false.

Every ALTER takes its lock for an instant (lock_timeout 3 s). Downgrade puts
the old function and trigger back and drops the columns.

Revision ID: b3_moderation
Revises: b3_feedback_reviews
"""
import sqlalchemy as sa
from alembic import op

revision = "b3_moderation"
down_revision = "b3_feedback_reviews"
branch_labels = None
depends_on = None

_FN = """
CREATE OR REPLACE FUNCTION moa_club_listed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.listed := coalesce(NEW.is_verified, false) AND NOT coalesce(NEW.is_deleted, false){extra}
    AND (NEW.org_id IS NULL OR NOT EXISTS (SELECT 1 FROM organizations o WHERE o.id = NEW.org_id AND o.is_blocked));
  RETURN NEW;
END $$
"""
_TRIGGER = """
CREATE TRIGGER trg_clubs_listed BEFORE INSERT OR UPDATE OF {cols} ON clubs
FOR EACH ROW EXECUTE FUNCTION moa_club_listed()
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("club_threads", sa.Column("held_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("thread_comments", sa.Column("held_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("clubs", sa.Column("moderation_state", sa.String(10), nullable=False, server_default="ok"))
    op.add_column("clubs", sa.Column("moderation_note", sa.String(500), nullable=True))
    op.add_column("clubs", sa.Column("moderation_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("clubs", sa.Column("pushes_paused_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("clubs", sa.Column("pushes_note", sa.String(300), nullable=True))
    op.add_column("events", sa.Column("hidden_from_discovery", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute(_FN.format(extra="\n    AND coalesce(NEW.moderation_state, 'ok') <> 'blocked'"))
    op.execute("DROP TRIGGER IF EXISTS trg_clubs_listed ON clubs")
    op.execute(_TRIGGER.format(cols="is_verified, is_deleted, org_id, listed, moderation_state"))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TRIGGER IF EXISTS trg_clubs_listed ON clubs")
    op.execute(_FN.format(extra=""))
    op.execute(_TRIGGER.format(cols="is_verified, is_deleted, org_id, listed"))
    # A club that was blocked is listed again by its own rules.
    op.execute("UPDATE clubs SET listed = listed WHERE moderation_state = 'blocked'")
    op.drop_column("events", "hidden_from_discovery")
    for col in ("pushes_note", "pushes_paused_until", "moderation_at", "moderation_note", "moderation_state"):
        op.drop_column("clubs", col)
    op.drop_column("thread_comments", "held_at")
    op.drop_column("club_threads", "held_at")
