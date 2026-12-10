from datetime import datetime
from pydantic import BaseModel, Field
from typing import Optional, List


class BadgeDefinitionResponse(BaseModel):
    id: int
    slug: str
    name: str
    description: str
    emoji: str
    badge_type: str
    trigger_metric: str
    threshold: float
    #: Batch 16 (admin B1): when the badge was made.
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AwardedBadgeResponse(BaseModel):
    id: int
    badge: BadgeDefinitionResponse
    awarded_at: datetime
    # Why an admin gave it by hand (D27): on /badges/me only, to the person
    # who has it; null for one earned automatically and on public lists.
    reason: Optional[str] = None

    class Config:
        from_attributes = True


class UserBadgesResponse(BaseModel):
    user_id: int
    badges: list[AwardedBadgeResponse] = Field(default_factory=list)
    total: int = 0


class ClubBadgesResponse(BaseModel):
    club_id: int
    badges: list[AwardedBadgeResponse] = Field(default_factory=list)
    total: int = 0


class BadgeDefinitionCreate(BaseModel):
    slug: str
    name: str
    description: str
    emoji: str
    badge_type: str
    trigger_metric: str
    threshold: float


class BadgeDefinitionUpdate(BaseModel):
    slug: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    emoji: Optional[str] = None
    trigger_metric: Optional[str] = None
    threshold: Optional[float] = None


class BadgeAdminResponse(BadgeDefinitionResponse):
    claimed_count: int = 0
    # Given in the last 7 / 30 days (D27, BL1 + B1).
    given_last_7_days: int = 0
    given_last_30_days: int = 0


class BadgeRecipientResponse(BaseModel):
    id: int
    entity_id: int  # user_id or club_id
    entity_name: str
    entity_email: Optional[str] = None
    awarded_at: datetime
    # The recipient's picture: a club's logo, or a person's photo, else the
    # avatar they picked (reports.service.avatar). An image's links by size
    # ({"thumbnail", "medium", ...}), or null.
    avatar: Optional[dict] = None
    #: Given by hand (batch 4 D, D27): why, and the admin's id. Null when earned on its own.
    reason: Optional[str] = None
    awarded_by: Optional[int] = None
    #: Batch 16 (admin B1): the event that earned it (its registration,
    #: check-in, rating or placing); null when given by hand or from before.
    event_name: Optional[str] = None

    class Config:
        from_attributes = True


class BadgeRecipientsListResponse(BaseModel):
    badge: BadgeDefinitionResponse
    recipients: List[BadgeRecipientResponse] = Field(default_factory=list)
    total: int = 0


class ManualAwardRequest(BaseModel):
    entity_id: int  # user_id or club_id
    #: Why it is given (D27); shown on the recipients list and in the audit log.
    reason: Optional[str] = Field(None, max_length=300)


class BadgeStatsResponse(BaseModel):
    badge: BadgeDefinitionResponse
    total_awarded: int = 0
    recent_awards: List[BadgeRecipientResponse] = Field(default_factory=list)
    awards_last_30_days: int = 0
    awards_last_7_days: int = 0
