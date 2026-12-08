"""A person's own "Download my data" requests (batch 4)."""
import uuid

import sqlalchemy as sa
from sqlalchemy import Column, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel

PENDING, READY, FAILED, EXPIRED = "pending", "ready", "failed", "expired"


class DataExports(AbstractSQLModel):
    __tablename__ = "data_exports"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    status = Column(String(10), nullable=False, default=PENDING, server_default=PENDING)
    requested_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))
    ready_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    expires_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: The gzipped NDJSON in the bucket (a private folder); none once expired.
    storage_key = Column(String(200), nullable=True)
    rows = Column(Integer, nullable=True)
    size_bytes = Column(Integer, nullable=True)
    error = Column(String(200), nullable=True)

    __table_args__ = (
        # A person's requests, newest first (their list and the daily limit).
        sa.Index("ix_data_exports_user", "user_id", "requested_at"),
        # One being made at a time per person.
        sa.Index("uq_data_exports_user_pending", "user_id", unique=True, postgresql_where=sa.text("status = 'pending'")),
        sa.CheckConstraint("status IN ('pending', 'ready', 'failed', 'expired')", name="ck_data_exports_status"),
    )
