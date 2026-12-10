from datetime import datetime
from typing import List

from pydantic import BaseModel, EmailStr
from app.core.response.base_model import CustomBaseModel


class VolunteerCreateRemove(CustomBaseModel):
    email_id: EmailStr
    full_name: str | None = None
    phone: str | None = None
    event_id: int | None = None
    club_id: int | None = None


class ListVolunteersResponse(CustomBaseModel):
    email: str
    is_approved: bool
    # When they confirmed they will be at the door (club O5); null: not yet.
    confirmed_at: datetime | None = None
    # Batch 17: when they were added (the row's created_at), as /team's `invited_at`.
    invited_at: datetime | None = None
    user_id: int | None = None
    profile_pic: str | None = None
    full_name: str | None = None


class CheckinRequest(CustomBaseModel):
    ticket_id: str


class MyEventsClubDetails(CustomBaseModel):
    id: int
    name: str
    slug: str
    logo: dict | None = None


class MyEventEventDetails(CustomBaseModel):
    id: int
    slug: str
    name: str
    poster: dict | None = None
    event_datetime: datetime
    has_fee: bool
    reg_fee: float | None = None
    max_participants: int | None = None
    club: MyEventsClubDetails
