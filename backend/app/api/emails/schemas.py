"""What the emails screens send and receive. camelCase on the wire, like
the design contract these carry."""
from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from app.core.layout.model import Wire
from app.core.mail.schema import EmailAttachments, EmailAudience, EmailDesign, EmailStage, EmailTemplateFields

MessageKindName = Literal["BROADCAST", "TEMPLATE", "TEST"]


class EmailTemplateOut(EmailTemplateFields):
    id: UUID
    club_id: int
    event_id: Optional[int]
    stage: EmailStage
    version: int
    source_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime


class EmailTemplateCreate(EmailTemplateFields):
    stage: EmailStage = "CUSTOM"


class MessageOut(Wire):
    id: UUID
    kind: MessageKindName
    template_id: Optional[UUID]
    scheduled: bool
    subject: Optional[str]
    body: str = ""
    audience: str
    roles: list[str] = Field(default_factory=list)
    channels: list[str] = Field(default_factory=list)
    status: Literal["SENDING", "SENT"]
    recipients: int
    sent_count: int
    failed_count: int
    skipped_count: int
    created_at: datetime
    created_by_name: Optional[str] = None
    #: What the providers' webhooks said (E4): delivered (or read), and
    #: bounced (or complained). On the message list; null elsewhere.
    delivered_count: Optional[int] = None
    bounced_count: Optional[int] = None
    #: Batch 17 (F4.1): the stage of the template it was sent from (INVITE,
    #: POST_EVENT, CUSTOM, REQUEST_RECEIVED...) and that template's trigger
    #: mode (MANUAL, ON_TICKETS, BEFORE_START, AFTER_END). Null for a message
    #: typed in the composer, or whose template is gone.
    stage: Optional[str] = None
    trigger_mode: Optional[str] = None
    #: Batch 21 (G79): the WhatsApp copies {sent, failed, skipped}, on a
    #: message sent with the "whatsapp" channel; null otherwise.
    whatsapp: Optional[dict] = None


class JourneyStageOut(Wire):
    stage: EmailStage
    label: str
    description: str
    template: EmailTemplateOut
    # When the timer will send it, if it has one and has not yet.
    due_at: Optional[datetime] = None
    last_message: Optional[MessageOut] = None


class TemplatesOut(Wire):
    journey: list[JourneyStageOut]
    custom: list[EmailTemplateOut]


class EmailContext(Wire):
    tokens: list[dict]
    sample_values: dict
    brand_primary: str
    logo_url: Optional[str]
    event_icon_url: Optional[str]
    stages: dict
    blocks: dict


class PreviewRequest(Wire):
    subject: str = Field(max_length=200)
    design: EmailDesign
    registration_id: Optional[UUID] = None


class PreviewResponse(Wire):
    subject: str
    html: str
    text: str
    # Template problems the editor should show, if any.
    problems: list[str] = Field(default_factory=list)


class TestSendRequest(PreviewRequest):
    to: EmailStr
    attachments: EmailAttachments = Field(default_factory=EmailAttachments)


class TestSendResponse(Wire):
    sent: bool
    to: str
    subject: str


class AudienceRequest(EmailAudience):
    pass


class AudienceCount(Wire):
    recipients: int
    without_email: int
    #: Batch 21 (G79): how many of them a WhatsApp copy would reach (opted
    #: in, a number, not bounced); 0 while the platform's sender is not set up.
    whatsapp: Optional[int] = None
    whatsapp_available: Optional[bool] = None


class MessageCreate(Wire):
    """A one-off email, typed now. `body` is paragraphs with the usual
    tokens and markup; a full `design` may be sent instead."""

    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=4000)
    design: Optional[EmailDesign] = None
    attachments: EmailAttachments = Field(default_factory=EmailAttachments)
    audience: EmailAudience = Field(default_factory=EmailAudience)
    # From the composer, so a double submit sends once.
    client_ref: Optional[UUID] = None
    # Batch 21 (G79): "email" always; "whatsapp" adds a WhatsApp copy to the
    # people of the audience who opted in (app/api/emails/whatsapp_channel.py).
    channels: list[Literal["email", "whatsapp"]] = Field(default_factory=lambda: ["email"], max_length=2)


class TemplateSendRequest(Wire):
    """Optional. From the page, so a double click sends once."""

    client_ref: Optional[UUID] = None


class MessageDeliveryOut(Wire):
    # A guest's registration; null for someone in the review queue (batch 4), who has `request_id`.
    registration_id: Optional[UUID] = None
    request_id: Optional[UUID] = None
    name: str
    email: Optional[str]
    ticket_id: Optional[str] = None
    channel: str
    status: str
    error: Optional[str] = None
    sent_at: Optional[datetime] = None


class ReadsByChannel(Wire):
    app: dict
    whatsapp: dict
    email: dict


class MessageFigures(Wire):
    """Batch 17 (F4.1); the rules are in app/api/emails/figures.py."""

    messages: int
    sends: int
    guests: int
    delivered_pct: int
    #: Read of reached over the app's pushes and WhatsApp; null when neither was used.
    read_pct: Optional[int] = None
    failed: int
    reads: ReadsByChannel


class MonthFigures(MessageFigures):
    month: str
    starts_at: datetime
    ends_at: datetime


class MessagePage(Wire):
    items: list[MessageOut]
    total: int
    page: int
    page_size: int
    #: Batch 17: the event's totals over every message (not only this page).
    summary: Optional[MessageFigures] = None
    #: Batch 17: the club's, over the current India calendar month (F4.1 "This month").
    this_month: Optional[MonthFigures] = None


class AfterEventDraft(Wire):
    template_id: UUID
    name: str
    subject: str
    enabled: bool
    trigger_mode: str
    due_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class RecommendScore(Wire):
    score: int
    would_recommend_pct: int
    passives_pct: int
    detractors_pct: int
    answers: int


class ThankYouSent(Wire):
    message_id: UUID
    sent_at: datetime
    recipients: int


class UnsubscribedBy(Wire):
    whatsapp: int
    email_complaints: int
    #: Batch 18: people who used the unsubscribe link of this event's marketing-style emails.
    email: int = 0


class AfterEventOut(Wire):
    """Batch 17 (F4.4): GET /events/{id}/messages/after."""

    thank_you: Optional[ThankYouSent] = None
    checked_in: int
    drafts: list[AfterEventDraft]
    drafts_total: int
    replies: int
    recommend: Optional[RecommendScore] = None
    unsubscribed: int
    unsubscribed_since: Optional[datetime] = None
    unsubscribed_by: UnsubscribedBy


class MessageDetail(Wire):
    message: MessageOut
    deliveries: list[MessageDeliveryOut]
    total: int
    page: int
    page_size: int


class ImageUpload(Wire):
    key: str
    url: str
    width: int
    height: int


class LibraryTemplateOut(EmailTemplateOut):
    label: str
    usage: dict
    #: The request emails' (docs/APPROVALS.md): the template key
    #: (`request_received`), their heading ("Registration review") and when
    #: each goes. Null for the journey and custom emails.
    key: Optional[str] = None
    group: Optional[str] = None
    when: Optional[str] = None


class LibraryOverview(BaseModel):
    """The Emails page: the library with its use and results, the month, what goes out next."""

    figures: dict
    previous: dict
    delta: Optional[dict] = None
    templates: list[LibraryTemplateOut]
    queue: list[dict]
    recent: list[dict]
    attention: dict
    all_time: dict
    generated_at: datetime
    #: Emails that go by themselves and are not edited here, each {key, name,
    #: subject, when, group, customisable}. The registration review emails
    #: were listed here until they became templates of the library (with
    #: `key`, `group` and `when`); none are listed now, and the list stays for
    #: the clients that read it.
    automatic: list[dict] = []


# --- an event's registration review emails (app/api/emails/review.py) -------------


class ReviewActor(Wire):
    id: Optional[int] = None
    name: Optional[str] = None


class ReviewResendOut(Wire):
    """One press of "Send to N people"."""

    id: UUID
    stage: EmailStage
    created_at: datetime
    created_by: Optional[ReviewActor] = None
    recipients: int
    sent: int
    failed: int
    skipped: int
    status: Literal["sending", "done"]


class ReviewEmailOut(Wire):
    stage: EmailStage
    label: Optional[str] = None
    #: When it goes by itself, and who a resend reaches, as the dashboard says them.
    when: Optional[str] = None
    who: Optional[str] = None
    #: Whose words the event sends: its own copy, the club's library email,
    #: or the club's still in MyOtherApp's words.
    source: Literal["event", "club", "default"]
    template: EmailTemplateOut
    club_template_id: Optional[UUID] = None
    resendable: bool
    #: How many people a resend would reach right now.
    eligible: int
    last_resend: Optional[ReviewResendOut] = None


class ReviewResendCount(Wire):
    eligible: int
    without_email: int


class ReviewResendRequest(Wire):
    """From the page, one per press: the same again sends nothing more."""

    client_ref: UUID
