from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

#: Speakers one session may name.
MAX_SESSION_SPEAKERS = 20


def _blank_to_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def _link(v):
    """Batch 25: a slides or recording link: blank clears it; else an https link."""
    v = _blank_to_none(v)
    if v is None:
        return None
    if not isinstance(v, str) or not v.lower().startswith("https://") or len(v) <= len("https://") or any(c.isspace() for c in v):
        raise ValueError("Give an https:// link.")
    return v


class AgendaItemIn(BaseModel):
    starts_at: datetime
    ends_at: Optional[datetime] = None
    title: str = Field(min_length=1, max_length=160)
    description: Optional[str] = Field(default=None, max_length=1000)
    speaker: Optional[str] = Field(default=None, max_length=120)
    speaker_photo_key: Optional[str] = Field(default=None, max_length=300)
    location: Optional[str] = Field(default=None, max_length=120)
    #: Batch 25: links to the talk's slides and recording (https; blank clears).
    slides_url: Optional[str] = Field(default=None, max_length=500)
    recording_url: Optional[str] = Field(default=None, max_length=500)
    # The session's speakers, picked from this event's speakers (their ids);
    # `speaker` stays for free text and for older clients.
    event_speaker_ids: Optional[list[int]] = Field(default=None, max_length=MAX_SESSION_SPEAKERS)

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Give the block a title.")
        return v

    @field_validator("description", "speaker", "speaker_photo_key", "location", mode="before")
    @classmethod
    def _blank(cls, v):
        return _blank_to_none(v)

    @field_validator("slides_url", "recording_url", mode="before")
    @classmethod
    def _links(cls, v):
        return _link(v)

    @model_validator(mode="after")
    def _ends_after(self):
        if self.ends_at is not None and self.ends_at <= self.starts_at:
            raise ValueError("A block must end after it starts.")
        return self


class AgendaItemPatch(BaseModel):
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None
    title: Optional[str] = Field(default=None, min_length=1, max_length=160)
    description: Optional[str] = Field(default=None, max_length=1000)
    speaker: Optional[str] = Field(default=None, max_length=120)
    speaker_photo_key: Optional[str] = Field(default=None, max_length=300)
    location: Optional[str] = Field(default=None, max_length=120)
    slides_url: Optional[str] = Field(default=None, max_length=500)
    recording_url: Optional[str] = Field(default=None, max_length=500)
    # Replaces the session's speakers ([] clears them); left out, they stay.
    event_speaker_ids: Optional[list[int]] = Field(default=None, max_length=MAX_SESSION_SPEAKERS)

    @field_validator("description", "speaker", "speaker_photo_key", "location", mode="before")
    @classmethod
    def _blank(cls, v):
        return _blank_to_none(v)

    @field_validator("slides_url", "recording_url", mode="before")
    @classmethod
    def _links(cls, v):
        return _link(v)


class SessionSpeaker(BaseModel):
    event_speaker_id: int
    name: str
    photo_thumbnail: Optional[str] = None
    # The speaker's public page (/speakers/{slug}); null when the profile is hidden.
    profile_slug: Optional[str] = None


class AgendaItemOut(BaseModel):
    id: UUID
    event_id: int
    starts_at: datetime
    ends_at: Optional[datetime]
    title: str
    description: Optional[str]
    speaker: Optional[str]
    speaker_photo_key: Optional[str]
    speaker_photo_url: Optional[str]
    location: Optional[str]
    slides_url: Optional[str] = None
    recording_url: Optional[str] = None
    sort_order: int
    # Two blocks are parallel when their times overlap.
    parallel: bool
    # Its speakers from the event's speakers, in order (the speakers directory).
    event_speaker_ids: list[int] = []
    speakers: list[SessionSpeaker] = []


class AgendaOut(BaseModel):
    items: list[AgendaItemOut]
    timezone: str
    # Whether the organiser has saved a programme design; a kiosk shows it only then.
    has_programme: bool
