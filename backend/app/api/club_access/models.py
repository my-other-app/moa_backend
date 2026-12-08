"""The people a club lets into its dashboard, besides the club's own account.

A club signed in with one shared login: everyone who ran its events knew the
same password, nobody could be removed without changing it for all, and the
sign-in history could not say who did what. A member here has their own email
and password and a role. Signing in as a member opens a session *as the club*
— every club route keeps resolving "the club" from the club's own account, so
none of them changes — and the session carries the member's id, which the
auth dependency checks on every request (still a member, role allows this).

Who may do what is in `policy.py`; the club's own account is the owner.
"""
from sqlalchemy import Boolean, Column, ForeignKey, Index, Integer, String, text

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel
from app.db.mixins import TimestampsMixin

ROLES = ("admin", "editor", "door")
#: A member's role when none is chosen, and the one role every plan may give
#: (any other is the plan's `roles` feature; see subscriptions.gates).
DEFAULT_ROLE = "editor"
STATUSES = ("invited", "active", "removed")


class ClubMembers(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "club_members"

    id = Column(Integer, primary_key=True, autoincrement=True)
    club_id = Column(Integer, ForeignKey("clubs.id", ondelete="CASCADE"), nullable=False, index=True)
    # Lower-cased. One live membership per address: signing in by email has to
    # land on exactly one club.
    email = Column(String(100), nullable=False)
    full_name = Column(String(80), nullable=True)
    role = Column(String(16), nullable=False, default=DEFAULT_ROLE)
    status = Column(String(16), nullable=False, default="invited")
    password = Column(String(255), nullable=True)
    # sha256 of the link's token; the token itself only ever exists in the mail.
    invite_token_hash = Column(String(64), nullable=True, index=True)
    invite_expires_at = Column(TZAwareDateTime(), nullable=True)
    invited_at = Column(TZAwareDateTime(), nullable=True)
    accepted_at = Column(TZAwareDateTime(), nullable=True)
    removed_at = Column(TZAwareDateTime(), nullable=True)
    last_seen_at = Column(TZAwareDateTime(), nullable=True)
    #: The WhatsApp permission: reads and answers the club's own WhatsApp
    #: inbox and its templates (app/api/club_whatsapp). Whatever the role,
    #: only the owner gives it; message content is for those who have it.
    whatsapp = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    #: The Mail permission: reads, answers and sends from the club's mailbox
    #: (app/api/club_mailbox). Whatever the role, only the owner gives it.
    mail = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    #: The named team they are on (O26, E6): at most one, and nothing to do
    #: with the role -- what they may do stays the role's alone.
    team_id = Column(Integer, ForeignKey("club_teams.id", ondelete="SET NULL"), nullable=True)

    __table_args__ = (
        Index("uq_club_members_live_email", "email", unique=True, postgresql_where=text("status <> 'removed'")),
        Index("ix_club_members_team", "team_id", postgresql_where=text("team_id IS NOT NULL")),
    )


#: The most teams a club may name.
MAX_TEAMS = 50


class ClubTeams(AbstractSQLModel, TimestampsMixin):
    """A named team in a club ("Core team", "Design"), O26 / batch 6 E6.

    A label for people, not a permission: each member is on one team at most
    (club_members.team_id), the club's own account too (`has_owner`, one team
    per club at most). Owners and admins name, rename and delete teams and
    put people on them; deleting a team leaves its people on none."""

    __tablename__ = "club_teams"

    id = Column(Integer, primary_key=True, autoincrement=True)
    club_id = Column(Integer, ForeignKey("clubs.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(60), nullable=False)
    has_owner = Column(Boolean, nullable=False, default=False, server_default=text("false"))

    __table_args__ = (
        # One name per club, case ignored; also the list's keyset (name, id).
        Index("uq_club_teams_club_name", "club_id", text("lower(name)"), unique=True),
        Index("uq_club_teams_owner", "club_id", unique=True, postgresql_where=text("has_owner")),
    )
