"""Named teams in a club (batch 6, E6 / O26).

- club_teams: a new, empty table, so its indexes are made with it
  (uq_club_teams_club_name on (club_id, lower(name)), uq_club_teams_owner
  per club WHERE has_owner).
- club_members.team_id: nullable add; fk_club_members_team -> club_teams.id
  ON DELETE SET NULL added NOT VALID then validated; ix_club_members_team
  CONCURRENTLY (an INVALID leftover is rebuilt).

Revision ID: b6_club_teams
Revises: b6_walk_up
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_club_teams"
down_revision = "b6_walk_up"
branch_labels = None
depends_on = None

FK = "fk_club_members_team"
IX = "ix_club_members_team"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.create_table(
        "club_teams",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("club_id", sa.Integer(), sa.ForeignKey("clubs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("has_owner", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.execute("CREATE UNIQUE INDEX uq_club_teams_club_name ON club_teams (club_id, lower(name))")
    op.execute("CREATE UNIQUE INDEX uq_club_teams_owner ON club_teams (club_id) WHERE has_owner")
    op.add_column("club_members", sa.Column("team_id", sa.Integer(), nullable=True))
    op.execute(f"ALTER TABLE club_members ADD CONSTRAINT {FK} FOREIGN KEY (team_id) REFERENCES club_teams (id) ON DELETE SET NULL NOT VALID")
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE club_members VALIDATE CONSTRAINT {FK}")
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": IX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {IX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {IX} ON club_members (team_id) WHERE team_id IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {IX}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(f"ALTER TABLE club_members DROP CONSTRAINT IF EXISTS {FK}")
    op.drop_column("club_members", "team_id")
    op.drop_table("club_teams")
