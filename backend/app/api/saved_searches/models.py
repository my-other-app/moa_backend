"""Batch 23: saved-search alerts (app X5 "Notify me when one is posted")."""
from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy import Column, Date, Float, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import ARRAY, UUID

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel


class SavedSearches(AbstractSQLModel):
    """One person's saved search. Matched when a public event is published
    (app/api/saved_searches/service.py); at most one alert a day each."""

    __tablename__ = "saved_searches"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE", name="fk_saved_searches_user"), nullable=False)
    q = Column(String(100), nullable=True)
    #: Topic ids (any of them); empty: no topic.
    topic_ids = Column(ARRAY(Integer), nullable=False, default=list, server_default=sa.text("'{}'::integer[]"))
    interest_id = Column(Integer, nullable=True)
    category_id = Column(Integer, nullable=True)
    when = Column(String(16), nullable=False, default="any", server_default="any")
    price = Column(String(8), nullable=False, default="any", server_default="any")
    type = Column(String(10), nullable=False, default="any", server_default="any")
    lat = Column(Float, nullable=True)
    lng = Column(Float, nullable=True)
    radius_km = Column(Float, nullable=True)
    #: The place's name as the app showed it ("Kochi").
    place = Column(String(80), nullable=True)
    last_notified_on = Column(Date, nullable=True)
    last_event_id = Column(Integer, nullable=True)
    last_notified_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"), default=sa.func.now())

    __table_args__ = (
        sa.Index("ix_saved_searches_user", "user_id", "created_at"),
        # Matching: by topic (overlap), and place-only searches by latitude band.
        sa.Index("ix_saved_searches_topics", "topic_ids", postgresql_using="gin"),
        sa.Index("ix_saved_searches_place", "lat", postgresql_where=sa.text("cardinality(topic_ids) = 0 AND lat IS NOT NULL")),
    )
