"""'Message the speaker' lands in the hosting club's inbox, tagged with the
speaker (batch 8, owner decision of 8 Dec).

- club_mail_threads.speaker_profile_id integer NULL (catalogue only), a
  foreign key to speaker_profiles ON DELETE SET NULL added NOT VALID, then
  validated.
- ix_club_mail_threads_speaker (club_id, speaker_profile_id, last_message_at
  DESC NULLS LAST, id DESC) WHERE speaker_profile_id IS NOT NULL, CONCURRENTLY (an
  INVALID leftover is rebuilt): the inbox filtered to one speaker.

Revision ID: b8_speaker_message
Revises: b8_rating_privacy
"""
import sqlalchemy as sa
from alembic import op

revision = "b8_speaker_message"
down_revision = "b8_rating_privacy"
branch_labels = None
depends_on = None

FK = "fk_club_mail_threads_speaker"
IX = "ix_club_mail_threads_speaker"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE club_mail_threads ADD COLUMN IF NOT EXISTS speaker_profile_id integer")
    op.execute(f"ALTER TABLE club_mail_threads DROP CONSTRAINT IF EXISTS {FK}")
    op.execute(f"ALTER TABLE club_mail_threads ADD CONSTRAINT {FK} FOREIGN KEY (speaker_profile_id) "
               "REFERENCES speaker_profiles (id) ON DELETE SET NULL NOT VALID")
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE club_mail_threads VALIDATE CONSTRAINT {FK}")
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": IX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {IX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {IX} ON club_mail_threads "
                       "(club_id, speaker_profile_id, last_message_at DESC NULLS LAST, id DESC) WHERE speaker_profile_id IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {IX}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(f"ALTER TABLE club_mail_threads DROP CONSTRAINT IF EXISTS {FK}")
    op.execute("ALTER TABLE club_mail_threads DROP COLUMN IF EXISTS speaker_profile_id")
