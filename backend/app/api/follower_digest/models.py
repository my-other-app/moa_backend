"""The daily follower digest's record (batch 19): one row per person per day
a digest was written for. Migration b19_follower_digest."""
import sqlalchemy as sa
from sqlalchemy import BigInteger, Column, Date, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel


class FollowerDigests(AbstractSQLModel):
    __tablename__ = "follower_digests"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE", name="fk_follower_digests_user"), nullable=False)
    #: The day it is for, in India (Asia/Kolkata).
    day = Column(Date, nullable=False)
    #: The events listed were published after window_start (none: the run's
    #: own start) and up to window_end; the next digest starts at window_end.
    window_start = Column(TZAwareDateTime(timezone=True), nullable=True)
    window_end = Column(TZAwareDateTime(timezone=True), nullable=False)
    #: What it listed: [{"club_id", "name", "event_ids": [...]}].
    clubs = Column(JSONB, nullable=False, default=list, server_default=sa.text("'[]'::jsonb"))
    #: pending -> sending -> sent | failed | skipped.
    status = Column(String(10), nullable=False, default="pending", server_default="pending")
    error = Column(String(300), nullable=True)
    claimed_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    sent_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))

    __table_args__ = (sa.Index("uq_follower_digests_person_day", "user_id", "day", unique=True),)
