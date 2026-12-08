"""Reports: the club told, and its moderators' action (batch 6, D11).

- content_reports.club_told_at, club_action varchar(20), club_action_at,
  club_action_by: nullable, catalogue-only adds.
- fk_content_reports_club_action_by → users.id ON DELETE SET NULL, added
  NOT VALID then validated (a scan with no write lock; every value is NULL).

Revision ID: b6_report_club_side
Revises: b6_suppressions_trgm
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_report_club_side"
down_revision = "b6_suppressions_trgm"
branch_labels = None
depends_on = None

FK = "fk_content_reports_club_action_by"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("content_reports", sa.Column("club_told_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("content_reports", sa.Column("club_action", sa.String(20), nullable=True))
    op.add_column("content_reports", sa.Column("club_action_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("content_reports", sa.Column("club_action_by", sa.Integer(), nullable=True))
    op.execute(f"ALTER TABLE content_reports ADD CONSTRAINT {FK} FOREIGN KEY (club_action_by) REFERENCES users (id) ON DELETE SET NULL NOT VALID")
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE content_reports VALIDATE CONSTRAINT {FK}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(f"ALTER TABLE content_reports DROP CONSTRAINT IF EXISTS {FK}")
    for col in ("club_action_by", "club_action_at", "club_action", "club_told_at"):
        op.drop_column("content_reports", col)
