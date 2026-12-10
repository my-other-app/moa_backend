import enum
from datetime import datetime, timezone
from sqlalchemy import (
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Float,
    UniqueConstraint,
)
from sqlalchemy import Index, text
from sqlalchemy.orm import relationship
from app.db.base import AbstractSQLModel
from app.core.utils.db_fields import TZAwareDateTime
from app.db.mixins import TimestampsMixin


class BadgeType(enum.Enum):
    user = "user"
    club = "club"


class BadgeDefinitions(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "badge_definitions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    slug = Column(String(50), nullable=False, unique=True)
    name = Column(String(100), nullable=False)
    description = Column(String(255), nullable=False)
    emoji = Column(String(10), nullable=False)
    badge_type = Column(Enum(BadgeType), nullable=False)
    trigger_metric = Column(String(50), nullable=False)  # e.g. "events_attended", "events_hosted"
    threshold = Column(Float, nullable=False, default=1)
    #: In the Trash (batch 3, S5): not awarded, not shown, awards kept;
    #: restore brings it back as it was. DELETE /badges/admin/{id} still
    #: deletes for good ("Delete now").
    deleted_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    deleted_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    __table_args__ = (
        # The Trash list (migration b3_trash_badges_speakers).
        Index("ix_badge_definitions_trash", text("deleted_at DESC"), text("id DESC"), postgresql_where=text("deleted_at IS NOT NULL")),
    )


class UserBadges(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "user_badges"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    badge_id = Column(Integer, ForeignKey("badge_definitions.id"), nullable=False)
    awarded_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    #: Given by hand (batch 4 D, D27): why, and by which admin. Null when the
    #: badge was earned on its own.
    reason = Column(String(300), nullable=True)
    awarded_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_user_badges_awarded_by"), nullable=True)
    #: Batch 16 (admin B1): the event whose registration, check-in, rating or
    #: placing earned it. Null when given by hand, and for awards from before.
    #: No foreign key (an event's hard delete would then walk every award
    #: for it with no index): an award of an event gone reads its name as null.
    event_id = Column(Integer, nullable=True)

    user = relationship("Users", foreign_keys=[user_id])
    badge = relationship("BadgeDefinitions")

    __table_args__ = (
        UniqueConstraint("user_id", "badge_id", name="uq_user_badge"),
        # A badge's recipients, newest first, and its counts (batch 4 D).
        Index("ix_user_badges_badge", "badge_id", text("awarded_at DESC")),
    )


class ClubBadges(AbstractSQLModel, TimestampsMixin):
    __tablename__ = "club_badges"

    id = Column(Integer, primary_key=True, autoincrement=True)
    club_id = Column(Integer, ForeignKey("clubs.id"), nullable=False)
    badge_id = Column(Integer, ForeignKey("badge_definitions.id"), nullable=False)
    awarded_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    reason = Column(String(300), nullable=True)
    awarded_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_club_badges_awarded_by"), nullable=True)
    #: Batch 16 (admin B1): the event whose check-in or rating earned it; null otherwise.
    event_id = Column(Integer, nullable=True)

    club = relationship("Clubs")
    badge = relationship("BadgeDefinitions")

    __table_args__ = (
        UniqueConstraint("club_id", "badge_id", name="uq_club_badge"),
        Index("ix_club_badges_badge", "badge_id", text("awarded_at DESC")),
    )
