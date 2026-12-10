from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.api.deliveries.schemas import ChannelSummary, DeliveryBrief

CertificateAudience = Literal["checked_in", "everyone", "roles"]

AUDIENCE_LABEL = {
    "checked_in": ("Everyone who checked in", "The usual rule: a certificate says they were there."),
    "everyone": ("Everyone registered", "Including no-shows -- for an online event, or a course."),
    "roles": ("Certain roles", "Speakers, staff, or attendees only."),
}


class IssueRequest(BaseModel):
    audience: CertificateAudience = "checked_in"
    roles: list[str] = Field(default_factory=list, max_length=10)


class IssuePreview(BaseModel):
    eligible: int
    already_issued: int
    to_issue: int
    # Issued with a design older than the current one; re-issuing refreshes them.
    outdated: int


class IssueResponse(BaseModel):
    issued: int
    refreshed: int
    already_issued: int


class CertificateSummary(BaseModel):
    issued: int
    revoked: int
    attended: int
    registrations: int
    outdated: int
    #: Issued (revoked or not) with another design than their role's now:
    #: what POST .../certificates/apply-design would change (contract §6).
    other_design: int = 0
    design_version: int
    channels: list[ChannelSummary]
    #: Batch 9: "Certificate after feedback" is on, and how many issued
    #: certificates still wait for their guest's feedback.
    after_feedback: bool = False
    waiting_feedback: int = 0
    #: Batch 10: when the survey closed and the lock lifted for everyone; null while it holds.
    unlocked_at: Optional[datetime] = None


class CertificateSettingsIn(BaseModel):
    """Batch 9: "Certificate after feedback" (off by default)."""
    after_feedback: bool


class CertificateSettings(BaseModel):
    after_feedback: bool
    #: Issued certificates still waiting for their guest's feedback.
    waiting_feedback: int = 0
    #: Batch 10: when the survey closed and the lock lifted for everyone
    #: (7 days after it went out); null while the lock holds.
    unlocked_at: Optional[datetime] = None


class ApplyDesignRequest(BaseModel):
    """The club's confirmation: true, or nothing changes."""

    confirm: bool = False


class ApplyDesignResponse(BaseModel):
    updated: int
    #: The design each role's certificates now keep: a design id, or "custom".
    designs: dict[str, str]


class CertificateRow(BaseModel):
    registration_id: UUID
    ticket_id: str
    number: str
    #: Its public page, by the certificate's public id (null on none).
    certificate_url: Optional[str] = None
    name: str
    email: Optional[str]
    role: str
    status: Literal["issued", "revoked"]
    issued_at: Optional[datetime]
    revoked_at: Optional[datetime]
    design_version: int
    deliveries: list[DeliveryBrief] = Field(default_factory=list)


class CertificatePage(BaseModel):
    items: list[CertificateRow]
    total: int
    page: int
    page_size: int


class CertificateState(BaseModel):
    registration_id: UUID
    number: str
    revoked_at: Optional[datetime]


class Verification(BaseModel):
    """Public. Says only what a verifier needs: genuine or not, valid or
    revoked, whose, for what, from whom, when. Never an address, a phone,
    a ticket id or any id of a row (tests/test_certificate_verify.py holds
    the keys to exactly these). Every answer has every key."""

    valid: bool
    reason: Literal["ok", "revoked", "not_found"]
    number: Optional[str] = None
    attendee_name: Optional[str] = None
    event_name: Optional[str] = None
    org_name: Optional[str] = None
    # The issuing club's page on the site, /clubs/{org_slug}: only while the
    # club is public.
    org_slug: Optional[str] = None
    issued_at: Optional[datetime] = None


class FileCheck(BaseModel):
    """Public. The SHA-256 of each copy of a valid certificate handed out,
    for a browser to compare a file with without sending it anywhere.
    Not available: nothing to compare with (or no such certificate)."""

    available: bool
    sha256: list[str] = Field(default_factory=list)


class SampleEstimate(BaseModel):
    minutes: int
    #: Certificates drawn a minute, from how long this sample took.
    per_minute: int
    #: "Takes about N minutes" ("Takes under a minute" for one or less).
    text: str


class SamplePreview(BaseModel):
    """Batch 12 (Figma F9.3): the event's certificate design for a sample guest."""

    #: A signed link to the PNG, good for an hour.
    image_url: str
    #: When this picture was drawn (it is kept until the design or the event's details change).
    made_at: datetime
    design_version: int
    #: The sample's serial, e.g. "GH-0001" (the club's initials).
    serial: str
    sample_name: str
    #: Who issuing would reach: those checked in, else everyone registered (`guests_basis`).
    guests: int
    guests_basis: str
    estimate: SampleEstimate
    #: True when the kept picture was reused.
    cached: bool
