"""Designed emails: the club's library, each event's copies, and every
message sent from one.

An event starts with the four journey emails copied from the club's
library (itself seeded from the starters the first time it is asked for),
so a club that designs once sends the same emails at every event. A send
freezes the design into a message with one delivery per guest; workers then
claim, render and send them, a few at a time, and record what happened
(app/api/deliveries/pipeline.py). The minute sweep only queues: a timed
email becomes a message and a job, and a 10,000-guest reminder takes its
turn at the provider beside everyone else's instead of in front of them.
"""
import asyncio
import base64
import logging
import time
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import cast, func, inspect, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, selectinload

from app.api.club_optouts import service as optouts
from app.api.clubs.models import Clubs
from app.api.deliveries import pipeline
from app.api.deliveries import service as deliveries
from app.api.deliveries.models import UNFINISHED, DeliveryAttempts, DeliveryChannel, DeliveryStatus
from app.api.emails.models import EmailStage, EmailTemplates, MessageDeliveries, MessageKind, MessageStatus, Messages
from app.api.events.documents import (
    EVENT_TIMEZONE,
    fetch_bytes,
    layout_colors,
    layout_sample_values,
    layout_values,
    qr_data_url,
    qr_png_base64,
)
from app.api.events.models import EventRegistrationsLink, Events
from app.api.events.tickets import poster_url, ticket_document
from app.api.message_quota import service as quota
from app.api.templates_audience import RegistrationRole
from app.config import settings
from app.core import jobs
from app.core.email import email as email_mod
from app.core.email import transport
from app.core.mail import links, suppression
from app.core.mail.render import RenderInput, parse_email_template, render_email, sample_email_values, uses_qr
from app.core.mail.schema import (
    EMAIL_BLOCK_META,
    EMAIL_ONLY_TOKENS,
    EMAIL_STAGE_META,
    JOURNEY_STAGES,
    LIBRARY_STAGES,
    REQUEST_STAGES,
    REQUEST_TOKEN_STAGES,
    REQUEST_TOKENS,
    EmailAttachments,
    EmailAudience,
    EmailDesign,
    EmailTemplateFields,
    EmailTrigger,
)
from app.core.mail.starters import email_starter
from app.core.storage import bucket, objects
from app.core.storage.images import image_ext
from app.core.utils.db_fields import TZAwareDateTime
from app.db.locks import singleton
from app.response import CustomHTTPException
from app.db import lock_keys

logger = logging.getLogger(__name__)

STAGE_ORDER = {EmailStage(s): i for i, s in enumerate(JOURNEY_STAGES)}
STAGE_ORDER[EmailStage.CUSTOM] = len(JOURNEY_STAGES)
STAGE_ORDER.update({EmailStage(s): len(JOURNEY_STAGES) + 1 + i for i, s in enumerate(REQUEST_STAGES)})
#: The emails of an event that reviews every registration: the club's
#: library, and an event's own copy of any of them (app/api/emails/review.py).
REQUEST_EMAIL_STAGES = frozenset(EmailStage(s) for s in REQUEST_STAGES)
#: Where a club edits them: never made like another email.
LIBRARY_ONLY = (
    "These emails belong to the club's library: edit them in Emails, "
    "or give this event its own words in its Registration review section."
)
# Keeps a timer from sending an old event's reminder on the day it is deployed.
SWEEP_GRACE = timedelta(days=2)
SWEEP_LOCK = lock_keys.EMAIL_SWEEP
#: First key of the lock a template's send takes, so two clicks queue one message.
SEND_LOCK = lock_keys.EMAIL_SEND
#: A second click on Send while the first message is still going returns it.
DOUBLE_CLICK = timedelta(seconds=60)
#: A message still unfinished this long after it was made is not resumed:
#: "doors open in an hour" is worse than nothing five hours late.
RESUME_WINDOW = timedelta(hours=6)


# --- scope ----------------------------------------------------------------------


async def club_of(session, user) -> Clubs:
    club = await session.scalar(select(Clubs).where(Clubs.user_id == user.id, Clubs.is_deleted == False))
    if club is None:
        raise CustomHTTPException(404, message="No club for this account")
    return club


def image_prefix(*, event_id: Optional[int] = None, club_id: Optional[int] = None) -> str:
    """The folder an email's uploaded pictures go in. Made like every other
    folder (bucket.prefix): with S3_BASE_PATH empty it is `events/7/layout/`
    -- the designer's own folder for the event -- never `/events/7/layout/`."""
    if event_id is not None:
        return bucket.prefix("events", str(event_id), "layout")
    return bucket.prefix("clubs", str(club_id), "email")


def _own_key(key: str, *, event_id: Optional[int], club_id: Optional[int]) -> bool:
    """Whether an uploaded picture's key is in the club's email folder or
    the event's own folder (bucket.under: no `..` segments)."""
    folders = []
    if club_id is not None:
        folders.append(image_prefix(club_id=club_id))
    if event_id:
        folders.append(image_prefix(event_id=event_id))
    return bucket.under(key, folders)


def own_design(design: EmailDesign, *, event_id: Optional[int], club_id: Optional[int]) -> EmailDesign:
    """The design as a preview, a test send or a typed message may use it:
    an uploaded picture outside the club's email folder and the event's own
    folder is left out, and its block draws as no image, just as saving the
    design refuses it. Every request that brings a design of its own goes
    through this; a kept template was checked when it was saved."""
    def foreign(b) -> bool:
        return b.source == "upload" and bool(b.image_key) and not _own_key(b.image_key, event_id=event_id, club_id=club_id)

    if not any(foreign(b) for b in _image_blocks(design)):
        return design
    out = design.model_copy(deep=True)
    for b in _image_blocks(out):
        if foreign(b):
            b.image_key = None
    return out


# --- templates ------------------------------------------------------------------


def fields_of(tpl: EmailTemplates) -> EmailTemplateFields:
    return EmailTemplateFields.model_validate(
        {
            "name": tpl.name,
            "subject": tpl.subject,
            "design": tpl.design or {},
            "attachments": tpl.attachments or {},
            "audience": tpl.audience or {},
            "trigger": tpl.trigger or {},
            "channels": tpl.channels or ["email"],
            "enabled": tpl.enabled,
        }
    )


def _apply(tpl: EmailTemplates, fields: EmailTemplateFields) -> None:
    tpl.name = fields.name
    tpl.subject = fields.subject
    tpl.design = fields.design.model_dump(by_alias=True)
    tpl.attachments = fields.attachments.model_dump(by_alias=True)
    tpl.audience = fields.audience.model_dump(by_alias=True)
    tpl.trigger = fields.trigger.model_dump(by_alias=True)
    tpl.channels = list(fields.channels)
    tpl.enabled = fields.enabled


def _new(club_id: int, event_id: Optional[int], stage: EmailStage, fields: EmailTemplateFields, *, source_id=None, created_by=None) -> EmailTemplates:
    tpl = EmailTemplates(id=uuid.uuid4(), club_id=club_id, event_id=event_id, stage=stage, version=1, source_id=source_id, created_by=created_by)
    _apply(tpl, fields)
    return tpl


def _texts(subject: str, design: EmailDesign):
    """Every piece of template text in a design, with where it lives."""
    yield "subject", subject
    yield "theme.footer", design.theme.footer
    for b in design.blocks:
        k = b.kind
        if k in ("heading", "paragraph"):
            yield f"{k} {b.id}", b.text
        elif k == "list":
            for i, item in enumerate(b.items):
                yield f"list {b.id} item {i + 1}", item
        elif k == "button":
            yield f"button {b.id}", b.label
            yield f"button {b.id} link", b.href
        elif k == "image" and b.href:
            yield f"image {b.id} link", b.href
        elif k == "details":
            for r in b.rows:
                yield f"details {b.id} {r.label}", r.value
        elif k == "ticket_card":
            yield f"card {b.id} eyebrow", b.eyebrow
            yield f"card {b.id} title", b.title
            yield f"card {b.id} note", b.note
            for r in b.rows:
                yield f"card {b.id} {r.label}", r.value


def design_problems(subject: str, design: EmailDesign) -> list[str]:
    out = []
    for where, src in _texts(subject, design):
        for err in parse_email_template(src).errors:
            out.append(f"{where}: {err}")
    return out


def is_request(stage: EmailStage) -> bool:
    return stage in REQUEST_EMAIL_STAGES


def request_fixed(fields: EmailTemplateFields, stage: EmailStage) -> EmailTemplateFields:
    """A request email as it is kept: always on, sent by the server as the
    registration moves (no timer, no audience), and only the ticket one
    carries the ticket. The club changes its words; these stay."""
    out = fields.model_copy(deep=True)
    out.enabled = True
    out.trigger = EmailTrigger()
    out.audience = EmailAudience()
    out.channels = ["email"]
    ticket = stage is EmailStage.REQUEST_APPROVED
    out.attachments = EmailAttachments(ticket_pdf=ticket, certificate_pdf=False)
    return out


def request_token_problems(subject: str, design: EmailDesign, stage: EmailStage) -> list[str]:
    """A request email's own tokens used where they mean nothing: a pay link
    in a reminder, a decline note in the "thanks for registering" email."""
    out = []
    for where, src in _texts(subject, design):
        for key in parse_email_template(src).tokens:
            allowed = REQUEST_TOKEN_STAGES.get(key)
            if allowed is not None and stage.value not in allowed:
                out.append(f"{where}: {{{{{key}}}}} works only in the registration review emails that have it.")
    return out


def validate_fields(fields: EmailTemplateFields, *, event_id: Optional[int], club_id: int, stage: EmailStage = EmailStage.CUSTOM) -> None:
    problems = design_problems(fields.subject, fields.design) or request_token_problems(fields.subject, fields.design, stage)
    if problems:
        raise CustomHTTPException(422, message=problems[0], errors={"fields": {"design": problems}})
    for b in fields.design.blocks:
        if b.kind == "image" and b.source == "upload" and b.image_key and not _own_key(b.image_key, event_id=event_id, club_id=club_id):
            raise CustomHTTPException(422, message="That image belongs to another event.", errors={"fields": {"design": ["image: not this event's upload"]}})
    if fields.trigger.mode in ("BEFORE_START", "AFTER_END") and not fields.trigger.minutes:
        raise CustomHTTPException(422, message="Say how long before or after.", errors={"fields": {"trigger": "minutes"}})
    if stage is EmailStage.INVITE and fields.trigger.mode != "ON_TICKETS":
        raise CustomHTTPException(
            422,
            message="The invite goes out with the tickets. Use the pre-event email for a timed send.",
            errors={"fields": {"trigger": "The invite goes out with the tickets."}},
        )


def _sorted(templates: list[EmailTemplates]) -> list[EmailTemplates]:
    return sorted(templates, key=lambda t: (STAGE_ORDER.get(t.stage, 99), t.created_at or datetime.min.replace(tzinfo=timezone.utc)))


# A burst of first registrations used to copy an event's journey emails three
# to six times, so every attendee got each reminder that many times. The
# unique indexes on (event_id, stage) and, for the library, (club_id, stage)
# (journey stages only) now make a second copy impossible: the copies go in
# with ON CONFLICT DO NOTHING, and whoever comes second waits for the first
# to commit, inserts nothing, and reads back the first one's rows. No lock of
# our own is needed (the advisory locks that did this job are gone).

_ROW_COLUMNS = (
    "id", "club_id", "event_id", "stage", "name", "subject", "design", "attachments", "audience", "trigger",
    "channels", "enabled", "version", "source_id", "created_by",
)


def _row(club_id: int, event_id: Optional[int], stage: EmailStage, fields: EmailTemplateFields, *, source_id=None) -> dict:
    tpl = _new(club_id, event_id, stage, fields, source_id=source_id)
    now = datetime.now(timezone.utc)
    return {**{c: getattr(tpl, c) for c in _ROW_COLUMNS}, "created_at": now, "updated_at": now}


async def _insert_missing(session, rows: list[dict]) -> None:
    """Insert the journey emails nobody has yet; any another request inserted
    meanwhile is left as it is. No conflict target: the unique index that
    raises the conflict is uq_email_templates_event_stage or, for the library,
    uq_email_templates_library_stage, and the statement also runs (without
    the guarantee) on a database the migration has not reached yet."""
    await session.execute(pg_insert(EmailTemplates.__table__).values(rows).on_conflict_do_nothing())


def _library_query(club_id: int):
    return select(EmailTemplates).where(EmailTemplates.club_id == club_id, EmailTemplates.event_id.is_(None))


async def ensure_library(session, club_id: int) -> list[EmailTemplates]:
    """The club's library, with the four journey emails and the six request
    emails present (made from the starters the first time). Inserted, not
    committed: a caller that answers with their ids commits."""
    rows = list(await session.scalars(_library_query(club_id)))
    have = {t.stage for t in rows}
    missing = [EmailStage(s) for s in LIBRARY_STAGES if EmailStage(s) not in have]
    if missing:
        await _insert_missing(session, [_row(club_id, None, stage, email_starter(stage.value)) for stage in missing])
        rows = list(await session.scalars(_library_query(club_id)))
    return _sorted(rows)


async def ensure_event_templates(session, event: Events) -> list[EmailTemplates]:
    """The event's emails, with every journey stage present: copied from the
    club's library the first time, so a club's design carries over."""
    if event.club_id is None:
        raise CustomHTTPException(422, message="This event has no club, so it has no emails to send from.")
    query = select(EmailTemplates).where(EmailTemplates.event_id == event.id)
    rows = list(await session.scalars(query))
    have = {t.stage for t in rows if t.stage is not EmailStage.CUSTOM}
    missing = [EmailStage(s) for s in JOURNEY_STAGES if EmailStage(s) not in have]
    if missing:
        library = {t.stage: t for t in await ensure_library(session, event.club_id)}
        await _insert_missing(
            session,
            [_row(event.club_id, event.id, stage, fields_of(library[stage]), source_id=library[stage].id) for stage in missing],
        )
        await session.commit()
        rows = list(await session.scalars(query))
    return _sorted(rows)


async def template_of(session, template_id, *, event: Optional[Events] = None, club_id: Optional[int] = None) -> EmailTemplates:
    tpl = await session.get(EmailTemplates, template_id)
    if tpl is None:
        raise CustomHTTPException(404, message="Email not found")
    if event is not None and tpl.event_id != event.id:
        raise CustomHTTPException(404, message="Email not found")
    if event is None and (tpl.club_id != club_id or tpl.event_id is not None):
        raise CustomHTTPException(404, message="Email not found")
    return tpl


async def create_template(session, *, club_id: int, event_id: Optional[int], fields: EmailTemplateFields, stage: EmailStage = EmailStage.CUSTOM, created_by=None) -> EmailTemplates:
    if is_request(stage):
        # One of each in the library, made by ensure_library; never on an event.
        raise CustomHTTPException(422, message=LIBRARY_ONLY, errors={"fields": {"stage": LIBRARY_ONLY}})
    validate_fields(fields, event_id=event_id, club_id=club_id, stage=stage)
    if stage is not EmailStage.CUSTOM:
        dup = await session.scalar(select(EmailTemplates).where(EmailTemplates.club_id == club_id, EmailTemplates.event_id == event_id if event_id is not None else EmailTemplates.event_id.is_(None), EmailTemplates.stage == stage))
        if dup is not None:
            raise CustomHTTPException(409, message=f"There is already a {EMAIL_STAGE_META[stage.value]['label']} email.")
    tpl = _new(club_id, event_id, stage, fields, created_by=created_by)
    session.add(tpl)
    try:
        await session.commit()
    except IntegrityError:
        # The same journey stage made a moment ago by another request.
        await session.rollback()
        raise CustomHTTPException(409, message=f"There is already a {EMAIL_STAGE_META[stage.value]['label']} email.")
    return tpl


async def update_template(session, tpl: EmailTemplates, fields: EmailTemplateFields) -> EmailTemplates:
    if is_request(tpl.stage):
        fields = request_fixed(fields, tpl.stage)
    validate_fields(fields, event_id=tpl.event_id, club_id=tpl.club_id, stage=tpl.stage)
    before = (tpl.subject, tpl.design)
    _apply(tpl, fields)
    if (tpl.subject, tpl.design) != before:
        tpl.version = (tpl.version or 1) + 1
    await session.commit()
    return tpl


async def remove_template(session, tpl: EmailTemplates) -> None:
    if tpl.stage is not EmailStage.CUSTOM:
        raise CustomHTTPException(422, message="A journey email cannot be deleted. Turn it off instead.")
    await session.delete(tpl)
    await session.commit()


async def duplicate_template(session, tpl: EmailTemplates, created_by=None) -> EmailTemplates:
    if is_request(tpl.stage):
        # Its links (to pay, to cancel) mean nothing in an email sent by hand.
        raise CustomHTTPException(422, message="The registration review emails can't be copied. Edit the words instead.")
    fields = fields_of(tpl)
    fields.name = f"Copy of {fields.name}"[:80]
    fields.trigger = EmailTrigger()
    copy = _new(tpl.club_id, tpl.event_id, EmailStage.CUSTOM, fields, source_id=tpl.source_id, created_by=created_by)
    session.add(copy)
    await session.commit()
    return copy


async def save_to_library(session, tpl: EmailTemplates, club_id: Optional[int] = None) -> EmailTemplates:
    """This event's version becomes the club's default for the stage, so the
    next event starts from it. A custom email becomes a new library one.
    `club_id`: the library it goes to when not the event's club's -- a club
    co-hosting the event keeps a copy in its own (app/api/cohosts); the
    event's email still comes from the host's."""
    if tpl.event_id is None:
        return tpl
    if is_request(tpl.stage):
        # The event's own words stay the event's; the club edits its library itself.
        raise CustomHTTPException(422, message="An event's own registration review email can't be saved to the library. Edit the library's in Emails.")
    into = club_id or tpl.club_id
    fields = fields_of(tpl)
    target = None
    if tpl.stage is not EmailStage.CUSTOM:
        library = {t.stage: t for t in await ensure_library(session, into)}
        target = library.get(tpl.stage)
    if target is None:
        fields.trigger = EmailTrigger()
        target = _new(into, None, tpl.stage, fields, created_by=tpl.created_by)
        session.add(target)
    else:
        _apply(target, fields)
        target.version = (target.version or 1) + 1
    if into == tpl.club_id:
        tpl.source_id = target.id
    await session.commit()
    return target


async def reset_template(session, tpl: EmailTemplates) -> EmailTemplates:
    """Back to what the event started from: the library's version of the
    stage, or the starter. A library email goes back to MyOtherApp's own
    default (the starter); a custom one in the library has none."""
    if tpl.event_id is None:
        if tpl.stage is EmailStage.CUSTOM:
            raise CustomHTTPException(422, message="A custom email has no default to go back to.")
        _apply(tpl, email_starter(tpl.stage.value))
        tpl.version = (tpl.version or 1) + 1
        await session.commit()
        return tpl
    source = None
    if tpl.stage is not EmailStage.CUSTOM:
        library = {t.stage: t for t in await ensure_library(session, tpl.club_id)}
        source = library.get(tpl.stage)
    fields = fields_of(source) if source is not None else email_starter(tpl.stage.value)
    _apply(tpl, fields)
    tpl.version = (tpl.version or 1) + 1
    tpl.source_id = source.id if source is not None else None
    await session.commit()
    return tpl


# --- the journey ----------------------------------------------------------------


def due_at(event: Events, trigger: EmailTrigger) -> Optional[datetime]:
    if trigger.mode == "BEFORE_START" and trigger.minutes:
        return event.event_datetime - timedelta(minutes=trigger.minutes)
    if trigger.mode == "AFTER_END" and trigger.minutes:
        end = event.event_datetime + timedelta(hours=event.duration or 0)
        return end + timedelta(minutes=trigger.minutes)
    return None


async def last_message_for(session, tpl: EmailTemplates) -> Optional[Messages]:
    return await session.scalar(select(Messages).where(Messages.template_id == tpl.id).order_by(Messages.created_at.desc()).limit(1))


async def journey(session, event: Events) -> dict:
    templates = await ensure_event_templates(session, event)
    stages = []
    custom = []
    for tpl in templates:
        if tpl.stage is EmailStage.CUSTOM:
            custom.append(tpl)
            continue
        if is_request(tpl.stage):
            # The event's own review emails: listed by GET .../emails/review.
            continue
        last = await last_message_for(session, tpl)
        scheduled_sent = last is not None and last.scheduled
        meta = EMAIL_STAGE_META[tpl.stage.value]
        stages.append(
            {
                "stage": tpl.stage.value,
                "label": meta["label"],
                "description": meta["note"],
                "template": tpl,
                "due_at": None if scheduled_sent or not tpl.enabled else due_at(event, fields_of(tpl).trigger),
                "last_message": last,
            }
        )
    return {"journey": stages, "custom": custom}


# --- values and rendering --------------------------------------------------------


def organiser_email(event: Events) -> str:
    club = getattr(event, "club", None)
    return event.contact_email or (club.contact_email if club else None) or ""


def logo_url_of(event: Events) -> Optional[str]:
    club = getattr(event, "club", None)
    logo = getattr(club, "logo", None) if club is not None else None
    if isinstance(logo, dict):
        return logo.get("medium") or logo.get("original") or logo.get("large")
    return logo if isinstance(logo, str) else None


async def brand_primary(session, event: Events) -> str:
    """The ticket design's accent, so emails match the ticket."""
    from app.api.ticket_templates.service import get_template_for_event

    try:
        style = await get_template_for_event(session, event.id, role=None)
    except Exception:
        style = None
    return layout_colors(style or {}, getattr(event, "club", None))["primary"]


def doors_in(start: datetime, now: Optional[datetime] = None) -> str:
    """Minutes until the doors open, for a reminder sent just before."""
    now = now or datetime.now(timezone.utc)
    minutes = int((start - now).total_seconds() // 60)
    return str(max(minutes, 0))


def has_certificate(reg: EventRegistrationsLink) -> bool:
    return reg.certificate_issued_at is not None and reg.certificate_revoked_at is None


def guest_values(event: Events, reg: EventRegistrationsLink) -> dict:
    """Every token for this guest: the ticket's, the certificate's when they
    hold one, and the email-only ones."""
    v = layout_values(reg, event, "certificate" if has_certificate(reg) else "ticket")
    v["ticket_url"] = "" if reg.ticket_revoked_at else links.file_url("ticket", reg.ticket_id)
    # The certificate's file by its own public id, never the ticket id: an
    # email with a certificate in it is forwarded and posted.
    public_id = getattr(reg, "certificate_public_id", None)
    v["certificate_url"] = links.file_url("certificate", public_id) if has_certificate(reg) and public_id else ""
    v["organiser_email"] = organiser_email(event)
    v["event_start"] = f"{v['event_day'][:3]} {v['event_date']} · {v['event_time']}"
    v["doors_in"] = doors_in(event.event_datetime)
    # "Can't come? Give your ticket back": the guest's own signed link (app/api/ticket_cancel).
    from app.api.ticket_cancel.service import url_for as cancel_url_for

    v["cancel_ticket_url"] = cancel_url_for(reg.id, int(getattr(reg, "holder_version", 0) or 0)) if getattr(reg, "id", None) else ""
    # Their "I'm attending" poster page, signed (app/api/guest_posters); the page says when posters are off.
    from app.api.guest_posters.service import poster_page_url

    v["poster_url"] = "" if reg.ticket_revoked_at or not reg.ticket_id else poster_page_url(reg.ticket_id)
    # Their own feedback survey link, signed (app/api/live): the survey the club set in Live room → Feedback.
    from app.api.live.service import survey_link

    v["survey_url"] = survey_link(event, reg) if getattr(reg, "id", None) else ""
    # Batch 18: an online event's ticket page, signed (`?s=`, the ticket file's
    # signature), where the joining link shows from 15 minutes before the start.
    v["join_page_url"] = join_page_url(reg.ticket_id) if getattr(event, "is_online", False) and reg.ticket_id and not reg.ticket_revoked_at else ""
    # The code the door types when the QR will not scan (app.core.mail.schema).
    v.setdefault("ticket_code", reg.ticket_id or "")
    return v


def join_page_url(ticket_id: str) -> str:
    """The website's ticket page for this ticket, with the ticket link's
    signature: it asks GET /events/tickets/{ticket}/join (batch 17), which
    gives the joining link from 15 minutes before the start, and only while
    the ticket is good."""
    from urllib.parse import quote

    from app.core.public_urls import ticket_url

    return f"{ticket_url(quote(ticket_id, safe=''))}?s={links.file_token('ticket', ticket_id)}"


def sample_values(event) -> dict:
    return sample_email_values(layout_sample_values(event, "ticket"), organiser_email=organiser_email(event), api_origin=settings.PUBLIC_API_URL)


def sample_event(club: Clubs):
    """A stand-in event for the library's preview, which has none."""
    return SimpleNamespace(
        id=0, name="Sample event", event_datetime=datetime.now(timezone.utc) + timedelta(days=14), duration=3.0,
        location_name="Innovation Hall", contact_email=club.contact_email, additional_details=[], club=club, poster=None,
    )


@dataclass
class Outgoing:
    subject: str
    text: str
    html: str
    attachments: list = field(default_factory=list)
    design_version: int = 0


def _image_blocks(design: EmailDesign):
    return [b for b in design.blocks if b.kind == "image"]


async def compose(
    session,
    event: Events,
    reg: Optional[EventRegistrationsLink],
    subject: str,
    design: EmailDesign,
    attachments: EmailAttachments,
    *,
    brand: str,
    logo_url: Optional[str],
    values: Optional[dict] = None,
    cache: Optional[dict] = None,
    unsubscribe_url: Optional[str] = None,
) -> Outgoing:
    """The email as it will be sent: pictures inline by Content-ID so the
    message carries them, the guest's files attached when asked for.

    `cache` is a send's own: the pictures every guest's copy carries are
    fetched for the first guest and reused for the rest, rather than read
    from storage once a guest."""
    values = values if values is not None else (guest_values(event, reg) if reg is not None else sample_values(event))
    parts: list[dict] = []
    images: dict = {}

    def inline(data: Optional[bytes], cid: str) -> Optional[str]:
        if not data:
            return None
        parts.append({"filename": f"{cid}.{image_ext(data)}", "content": data, "content_id": cid})
        return f"cid:{cid}"

    async def fetched(fn, arg):
        key = (getattr(fn, "__name__", "fetch"), arg)
        if cache is not None and key in cache:
            return cache[key]
        data = await asyncio.to_thread(fn, arg)
        if cache is not None:
            cache[key] = data
        return data

    # Storage reads, image downloads, the QR and the render all block: they
    # run in a worker thread, so a send (the minute sweep's included) never
    # holds the event loop that every other request on this worker needs.
    blocks = _image_blocks(design)
    for b in blocks:
        if b.source == "upload" and b.image_key and b.image_key not in images:
            src = inline(await fetched(objects.get_bytes, b.image_key), f"img-{len(images) + 1}")
            if src:
                images[b.image_key] = src
    logo = inline(await fetched(fetch_bytes, logo_url), "org-logo") if design.theme.logo == "org_logo" and logo_url else None
    icon = inline(await fetched(fetch_bytes, poster_url(event) or ""), "event-icon") if any(b.source == "event_icon" for b in blocks) else None
    qr = None
    if uses_qr(design):
        png = await asyncio.to_thread(qr_png_base64, reg.ticket_id if reg is not None else "SAMPLE")
        qr = inline(base64.b64decode(png), "ticket-qr")
    out = await asyncio.to_thread(
        render_email,
        RenderInput(subject=subject, design=design, values=values, brand_primary=brand, logo_url=logo, event_icon_url=icon, images=images, qr_url=qr,
                    unsubscribe_url=unsubscribe_url),
    )
    version = 0
    if reg is not None:
        if attachments.ticket_pdf and reg.ticket_revoked_at is None:
            doc = await ticket_document(session, reg)
            version = doc.design_version
            parts.append({"filename": doc.filename, "content": doc.content})
        if attachments.certificate_pdf and has_certificate(reg):
            from app.api.events.certificates import certificate_document

            doc = await certificate_document(session, reg)
            parts.append({"filename": doc.filename, "content": doc.content})
    return Outgoing(subject=out.subject, text=out.text, html=out.html, attachments=parts, design_version=version)


async def loaded_registration(session, event_id: int, registration_id) -> EventRegistrationsLink:
    """A guest with what rendering needs in memory: the event, its club, the user."""
    reg = await session.scalar(
        deliveries._active(event_id)
        .options(joinedload(EventRegistrationsLink.event).joinedload(Events.club), joinedload(EventRegistrationsLink.event).selectinload(Events.cohost_clubs), joinedload(EventRegistrationsLink.user))
        .where(EventRegistrationsLink.id == registration_id)
    )
    if reg is None:
        raise CustomHTTPException(404, message="Registration not found")
    return reg


async def preview(session, event, subject: str, design: EmailDesign, *, registration_id=None, club_id: Optional[int] = None) -> dict:
    """What the editor shows: sample values, or a real guest's, with pictures
    by URL and the QR as data so nothing needs the network. Only the club's
    and the event's own uploads are shown (own_design); the library's sample
    event has no id, so its preview shows the club's alone."""
    design = own_design(design, event_id=getattr(event, "id", None), club_id=club_id if club_id is not None else getattr(event, "club_id", None))
    reg = await loaded_registration(session, event.id, registration_id) if registration_id is not None and getattr(event, "id", 0) else None
    values = guest_values(event, reg) if reg is not None else sample_values(event)
    if reg is not None:
        # A review email's own tokens have no value on a registration: the samples.
        for t in REQUEST_TOKENS:
            values.setdefault(t["key"], t["sample"])
    images = {b.image_key: objects.presigned_url(b.image_key) for b in _image_blocks(design) if b.source == "upload" and b.image_key}
    brand = await brand_primary(session, event) if getattr(event, "id", 0) else layout_colors({})["primary"]
    out = render_email(
        RenderInput(
            subject=subject, design=design, values=values, brand_primary=brand, logo_url=logo_url_of(event),
            event_icon_url=poster_url(event), images=images, qr_url=qr_data_url(reg.ticket_id if reg is not None else "SAMPLE") if uses_qr(design) else None,
        )
    )
    return {"subject": out.subject, "html": out.html, "text": out.text, "problems": design_problems(subject, design)}


async def send_test(session, event: Events, *, to: str, subject: str, design: EmailDesign, attachments: EmailAttachments, registration_id=None) -> dict:
    reg = await loaded_registration(session, event.id, registration_id) if registration_id is not None else None
    design = own_design(design, event_id=event.id, club_id=event.club_id)
    out = await compose(session, event, reg, subject, design, attachments, brand=await brand_primary(session, event), logo_url=logo_url_of(event))
    club = getattr(event, "club", None)
    # Nothing to write: the request's connection goes back before SES answers.
    await session.commit()
    await pipeline.send_with_backoff(
        email_mod.send_email, recipients=[to], subject=f"[Test] {out.subject}", text=out.text, html=out.html,
        attachments=out.attachments, sender_name=(club.name if club else None) or None,
    )
    return {"sent": True, "to": to, "subject": out.subject}


# --- audiences ------------------------------------------------------------------


def audience_query(event_id: int, audience: EmailAudience, for_email: bool = True):
    # An address that bounced is left alone until it is corrected, and one
    # that bounced or complained anywhere on the platform is left alone too.
    # `for_email=False` (batch 21, G79): the same people, whatever their
    # address, for the message's WhatsApp copy (emails/whatsapp_channel.py).
    q = deliveries._active(event_id)
    if for_email:
        q = q.where(
            EventRegistrationsLink.email_bounced_at.is_(None),
            suppression.not_suppressed(EventRegistrationsLink.email),
        )
    if audience.who == "CHECKED_IN":
        q = q.where(EventRegistrationsLink.is_attended == True)
    elif audience.who == "NOT_CHECKED_IN":
        q = q.where(EventRegistrationsLink.is_attended == False)
    elif audience.who == "CONFIRMED":
        # Holding the place: paid, or the event is free.
        free = select(Events.has_fee).where(Events.id == event_id).scalar_subquery()
        q = q.where(or_(EventRegistrationsLink.is_paid == True, free == False))  # noqa: E712
    elif audience.who == "WAITING_FOR_REVIEW":
        # Not registrations: the review queue's requests (review_queue_query).
        q = q.where(literal(False))
    if audience.roles:
        try:
            wanted = [RegistrationRole(r) for r in audience.roles]
        except ValueError:
            raise CustomHTTPException(422, message="Pick roles from attendee, speaker and staff.", errors={"fields": {"roles": "unknown role"}})
        q = q.where(EventRegistrationsLink.role.in_(wanted))
    if audience.registration_ids:
        q = q.where(EventRegistrationsLink.id.in_(list(audience.registration_ids)))
    return q


async def audience_count(session, event: Events, audience: EmailAudience) -> dict:
    """Counted by the database: it used to load every guest of the audience to count them."""
    if audience.who == "WAITING_FOR_REVIEW":
        return await _review_queue_count(session, event)
    no_email = or_(EventRegistrationsLink.email.is_(None), EventRegistrationsLink.email == "")
    total, without = (
        await session.execute(audience_query(event.id, audience).with_only_columns(func.count(), func.count().filter(no_email)))
    ).one()
    return {"recipients": (total or 0) - (without or 0), "without_email": without or 0}


# --- messages -------------------------------------------------------------------


async def _review_queue_count(session, event: Events) -> dict:
    """People in the review queue (pending requests), on ix_registration_requests_queue."""
    from app.api.approvals.models import PENDING, RegistrationRequests

    total = int(await session.scalar(select(func.count()).select_from(RegistrationRequests).where(
        RegistrationRequests.event_id == event.id, RegistrationRequests.status == PENDING)) or 0)
    return {"recipients": total, "without_email": 0}


async def existing_message(session, event: Events, client_ref) -> Optional[Messages]:
    return await session.scalar(select(Messages).where(Messages.event_id == event.id, Messages.client_ref == client_ref))


async def start_message(
    session,
    event: Events,
    *,
    kind: MessageKind,
    subject: str,
    design: EmailDesign,
    attachments: EmailAttachments,
    audience: EmailAudience,
    template: Optional[EmailTemplates] = None,
    scheduled: bool = False,
    body: str = "",
    client_ref=None,
    created_by=None,
) -> Messages:
    """The message and one pending delivery per guest, and the job that sends
    them (`enqueue_send`), in one transaction. Nothing is sent here: the job
    runs after the commit, in this process or the worker.

    Sent once however it is asked: a `client_ref` the event has seen returns
    that message (two at once: the unique index decides, and the second
    returns the first's), and a template sent again while its last manual
    send is still going returns that one -- the double click of a page that
    sends no client_ref."""
    if client_ref is not None:
        existing = await existing_message(session, event, client_ref)
        if existing is not None:
            return existing
    if template is not None and not scheduled and client_ref is None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :key)"),
            {"ns": SEND_LOCK, "key": zlib.crc32(str(template.id).encode()) - 2**31},
        )
        recent = await session.scalar(
            select(Messages)
            .where(
                Messages.template_id == template.id, Messages.scheduled == False,  # noqa: E712
                Messages.status == MessageStatus.SENDING, Messages.created_at >= datetime.now(timezone.utc) - DOUBLE_CLICK,
            )
            .order_by(Messages.created_at.desc())
            .limit(1)
        )
        if recent is not None:
            await session.commit()
            return recent
    now = datetime.now(timezone.utc)
    msg = Messages(
        id=uuid.uuid4(), event_id=event.id, client_ref=client_ref, kind=kind, template_id=template.id if template else None,
        design=design.model_dump(by_alias=True), attachments=attachments.model_dump(by_alias=True), scheduled=scheduled,
        subject=subject, body=body, audience="PICKED" if audience.registration_ids else audience.who, roles=list(audience.roles), channels=["email"],
        status=MessageStatus.SENDING, recipients=0, sent_count=0, failed_count=0, skipped_count=0, created_by=created_by,
        created_at=now, updated_at=now,
    )
    session.add(msg)
    try:
        await session.flush()
        # One statement for the whole audience, rather than an object a guest.
        table = MessageDeliveries.__table__
        common = (
            cast(literal(DeliveryChannel.email.name), table.c.channel.type), cast(literal(DeliveryStatus.pending.name), table.c.status.type),
            literal(0), literal(now, TZAwareDateTime()), literal(now, TZAwareDateTime()),
        )
        if audience.who == "WAITING_FOR_REVIEW":
            # Batch 4: the review queue's people, one delivery per pending request.
            from app.api.approvals.models import PENDING, RegistrationRequests as RR

            rows = select(func.gen_random_uuid(), literal(msg.id), RR.id, *common).where(
                RR.event_id == event.id, RR.status == PENDING, func.coalesce(RR.email, "") != "")
            target = "request_id"
        else:
            rows = audience_query(event.id, audience).with_only_columns(
                func.gen_random_uuid(), literal(msg.id), EventRegistrationsLink.id, *common,
            )
            target = "registration_id"
        inserted = await session.execute(
            pg_insert(table).from_select(
                ["id", "message_id", target, "channel", "status", "attempts", "created_at", "updated_at"], rows,
            )
        )
        msg.recipients = inserted.rowcount or 0
        # Its sending, written with it: committed together or not at all.
        await enqueue_send(session, msg.id)
        await session.commit()
    except IntegrityError:
        # The same client_ref, committed a moment ago by the other click.
        await session.rollback()
        existing = await existing_message(session, event, client_ref) if client_ref is not None else None
        if existing is None:
            raise
        return existing
    return msg


async def send_template(session, event: Events, tpl: EmailTemplates, *, scheduled: bool = False, created_by=None, client_ref=None) -> Messages:
    if is_request(tpl.stage):
        # Each goes to one person as their registration moves; sent again
        # only to the people it is for (POST .../emails/review/{stage}/resend).
        raise CustomHTTPException(422, message="A registration review email goes to each person by itself. Use Send again in Registration review.")
    if tpl.stage is EmailStage.INVITE:
        raise CustomHTTPException(
            422, message="The invite goes out with the tickets. Use Send tickets on the attendees page."
        )
    fields = fields_of(tpl)
    return await start_message(
        session, event, kind=MessageKind.TEMPLATE, subject=fields.subject, design=fields.design, attachments=fields.attachments,
        audience=fields.audience, template=tpl, scheduled=scheduled, created_by=created_by, client_ref=client_ref,
    )


def _paragraphs(body: str) -> list[dict]:
    chunks = [c.strip() for c in body.replace("\r\n", "\n").split("\n\n") if c.strip()]
    return [{"kind": "paragraph", "id": f"p{i + 1}", "text": c[:2000]} for i, c in enumerate(chunks)] or [{"kind": "paragraph", "id": "p1", "text": body.strip()[:2000]}]


async def design_for_broadcast(session, event: Events, body: str, design: Optional[EmailDesign]) -> EmailDesign:
    """A typed message wears the event's invite theme, so it looks like the
    rest of the club's mail."""
    if design is not None and design.blocks:
        return design
    templates = await ensure_event_templates(session, event)
    invite = next((t for t in templates if t.stage is EmailStage.INVITE), None)
    theme = fields_of(invite).design.theme.model_dump(by_alias=True) if invite is not None else {}
    return EmailDesign.model_validate({"theme": theme, "blocks": _paragraphs(body)})


async def send_broadcast(session, event: Events, *, subject: str, body: str, design: Optional[EmailDesign], attachments: EmailAttachments, audience: EmailAudience, client_ref=None, created_by=None) -> Messages:
    if not body.strip() and not (design is not None and design.blocks):
        raise CustomHTTPException(422, message="Write something to send.", errors={"fields": {"body": "Write something to send."}})
    full = own_design(await design_for_broadcast(session, event, body, design), event_id=event.id, club_id=event.club_id)
    problems = design_problems(subject, full)
    if problems:
        raise CustomHTTPException(422, message=problems[0], errors={"fields": {"body": problems}})
    return await start_message(
        session, event, kind=MessageKind.BROADCAST, subject=subject, design=full, attachments=attachments, audience=audience,
        body=body, client_ref=client_ref, created_by=created_by,
    )


@dataclass
class _MessageRun:
    """What every guest's copy of one message shares, read once."""

    message_id: uuid.UUID
    event_id: int
    event_name: str
    club_id: Optional[int]
    org_name: str
    subject: str
    design: EmailDesign
    attachments: EmailAttachments
    brand: str
    logo_url: Optional[str]
    assets: dict = field(default_factory=dict)
    #: What the message is to the club's quota (announcement, campaign,
    #: journey), and the club's terms, read once a send.
    kind: Optional[str] = None
    terms: Optional[quota.Terms] = None
    quota_terms: dict = field(default_factory=dict)
    #: A marketing email (app/api/club_optouts): it carries the unsubscribe
    #: link and skips people who unsubscribed from the club. Since batch 19 no
    #: event message is (they go to registrants); kept for a follower send.
    marketing: bool = False
    #: Batch 18: an online event's reminder (app/api/events/online_reminder.py):
    #: each guest's ticket is checked again as it goes.
    online_reminder: bool = False


def quota_kind(msg: Messages, template: Optional[EmailTemplates]) -> Optional[str]:
    """A typed message is an announcement; a journey email (the timed
    reminder, the thank-you) is journey; any other designed send is a
    campaign. A test send is not counted."""
    if msg.kind is MessageKind.TEST:
        return None
    if msg.kind is MessageKind.BROADCAST:
        return "announcement"
    if template is not None:
        return "campaign" if template.stage is EmailStage.CUSTOM else "journey"
    return "journey" if msg.scheduled else "campaign"


def _ticket_problem(reg: EventRegistrationsLink) -> Optional[str]:
    """Why an online reminder does not go to this guest, or None: the ticket
    was revoked or cancelled, not paid for on a paid event, or the event was
    called off since the reminder was queued."""
    from app.api.closeout.models import EventStatus

    event = reg.event
    if reg.is_deleted or reg.ticket_revoked_at is not None or not reg.ticket_id:
        return "the ticket was revoked or cancelled"
    if event is not None and event.has_fee and not reg.is_paid:
        return "the ticket is not paid for"
    if event is not None and (event.is_deleted or event.lifecycle is EventStatus.cancelled):
        return "the event was cancelled"
    return None


@dataclass
class _MessageClaim:
    id: uuid.UUID
    claimed_at: datetime
    attempts: int


async def _message_run(db: pipeline.Db, message_id) -> Optional[_MessageRun]:
    async with db.tx() as s:
        msg = await s.scalar(select(Messages).options(joinedload(Messages.event).joinedload(Events.club), joinedload(Messages.event).selectinload(Events.cohost_clubs)).where(Messages.id == message_id))
        if msg is None:
            return None
        event = msg.event
        club = getattr(event, "club", None)
        template = await s.get(EmailTemplates, msg.template_id) if msg.template_id is not None else None
        return _MessageRun(
            message_id=msg.id, event_id=event.id, event_name=event.name, club_id=event.club_id, org_name=(club.name if club else "") or "",
            subject=msg.subject or "", design=EmailDesign.model_validate(msg.design or {}),
            attachments=EmailAttachments.model_validate(msg.attachments or {}), brand=await brand_primary(s, event), logo_url=logo_url_of(event),
            kind=quota_kind(msg, template) if event.club_id is not None else None,
            # An event's messages go to its registrants or review queue: logistics (batch 19).
            marketing=event.club_id is not None and optouts.is_marketing(msg.kind, audience=optouts.REGISTRANTS),
            online_reminder=template is not None and template.stage is EmailStage.REMINDER and bool(getattr(event, "is_online", False)),
        )


async def _claim_message_rows(db: pipeline.Db, message_id, n: int) -> list[_MessageClaim]:
    """Up to n of the message's pending, due rows, each taken by this worker alone."""
    at = pipeline.now()
    picked = (
        select(MessageDeliveries.id)
        .where(
            MessageDeliveries.message_id == message_id, MessageDeliveries.status == DeliveryStatus.pending,
            or_(MessageDeliveries.next_attempt_at.is_(None), MessageDeliveries.next_attempt_at <= at),
        )
        .limit(n)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    rows = (
        await db.execute(
            update(MessageDeliveries)
            .where(MessageDeliveries.id.in_(picked), MessageDeliveries.status == DeliveryStatus.pending)
            .values(status=DeliveryStatus.sending, claimed_at=at, attempts=MessageDeliveries.attempts + 1, updated_at=at)
            .returning(MessageDeliveries.id, MessageDeliveries.attempts)
            .execution_options(synchronize_session=False)
        )
    ).all()
    return [_MessageClaim(id=r[0], claimed_at=at, attempts=r[1]) for r in rows]


async def _release_message_rows(db: pipeline.Db, claims: list) -> None:
    if not claims:
        return
    await db.execute(
        update(MessageDeliveries)
        .where(MessageDeliveries.id.in_([c.id for c in claims]), MessageDeliveries.status == DeliveryStatus.sending)
        .values(status=DeliveryStatus.pending, claimed_at=None, attempts=MessageDeliveries.attempts - 1, updated_at=pipeline.now())
        .execution_options(synchronize_session=False)
    )


async def _record_message_row(db: pipeline.Db, run: _MessageRun, c: _MessageClaim, values: dict, *, attempt: Optional[dict] = None, dead: bool = False) -> None:
    """One short transaction: the row's result, the attempt the provider
    took, the admins told of a dead one, and -- once it was sent -- the
    message counted against the club's monthly quota (once: by its id)."""
    async with db.tx() as s:
        res = await s.execute(
            update(MessageDeliveries)
            .where(MessageDeliveries.id == c.id, MessageDeliveries.status == DeliveryStatus.sending, MessageDeliveries.claimed_at == c.claimed_at)
            .values(claimed_at=None, updated_at=pipeline.now(), **values)
            .execution_options(synchronize_session=False)
        )
        if not res.rowcount:
            logger.warning("message delivery %s: the result came after its claim was given up; recorded the attempt only", c.id)
        if attempt and attempt.get("provider_id"):
            await s.execute(
                pg_insert(DeliveryAttempts.__table__)
                .values(id=uuid.uuid4(), message_delivery_id=c.id, created_at=pipeline.now(), **attempt)
                .on_conflict_do_nothing(index_elements=["provider_id"])
            )
        if dead and res.rowcount:
            await pipeline.alert_dead(s, event_id=run.event_id, club_id=run.club_id, event_name=run.event_name, what="message", error=values.get("error") or "")
        if values.get("status") is DeliveryStatus.sent and run.kind is not None:
            await quota.count(s, club_id=run.club_id, channel=quota.EMAIL, kind=run.kind, ref=f"message:{c.id}", terms=run.terms)


async def _handle_message_row(db: pipeline.Db, run: _MessageRun, c: _MessageClaim) -> None:
    """Worker: one guest. Records whatever happened."""
    async with db.tx() as s:
        d = await s.scalar(
            select(MessageDeliveries)
            .options(joinedload(MessageDeliveries.registration).options(joinedload(EventRegistrationsLink.event).joinedload(Events.club), joinedload(EventRegistrationsLink.event).selectinload(Events.cohost_clubs), joinedload(EventRegistrationsLink.user)),
                     joinedload(MessageDeliveries.request))
            .where(MessageDeliveries.id == c.id)
        )
        if d is None:
            return
        reg = d.registration
        values = None
        if reg is None and d.request is not None:
            # Batch 4: someone in the review queue. No ticket yet: their name
            # and address on a registration that is never saved, and nothing
            # of a ticket's (no QR of theirs, no files).
            ev = await s.scalar(select(Events).options(joinedload(Events.club), selectinload(Events.cohost_clubs)).where(Events.id == d.request.event_id))
            reg = EventRegistrationsLink(event_id=ev.id, full_name=d.request.full_name, email=d.request.email, phone=d.request.phone, ticket_id="")
            reg.event = ev
            values = guest_values(ev, reg)
        skip = None
        if not reg.email:
            skip = "no email address"
        elif reg.email_bounced_at is not None:
            skip = "that address bounced — correct it to send again"
        else:
            # It may have bounced elsewhere since the message was queued.
            found = (await suppression.reasons(s, [reg.email])).get(suppression.normal(reg.email))
            skip = suppression.why(found) if found is not None else None
        if skip is None and run.online_reminder:
            skip = _ticket_problem(reg)
        if skip is None and run.marketing and await optouts.opted_out(s, run.club_id, reg.email):
            skip = optouts.SKIP_REASON
        if skip is None and run.kind is not None:
            # Past Free's monthly emails, an announcement or campaign is held back.
            run.terms, skip = await quota.check(s, run.club_id, quota.EMAIL, run.kind, terms=run.terms, cache=run.quota_terms)
    if skip is not None:
        await _record_message_row(db, run, c, dict(status=DeliveryStatus.skipped, error=skip, next_attempt_at=None))
        return
    unsubscribe = optouts.url(run.club_id, reg.email, event_id=run.event_id, message_id=run.message_id) if run.marketing else None
    try:
        if values is not None:
            out = await compose(db, reg.event, None, run.subject, run.design, EmailAttachments(), brand=run.brand, logo_url=run.logo_url,
                                values=values, cache=run.assets, unsubscribe_url=unsubscribe)
        else:
            out = await compose(db, reg.event, reg, run.subject, run.design, run.attachments, brand=run.brand, logo_url=run.logo_url, cache=run.assets,
                                unsubscribe_url=unsubscribe)
        response = await pipeline.send_with_backoff(
            email_mod.send_email, recipients=[reg.email], subject=out.subject, text=out.text, html=out.html,
            attachments=out.attachments, sender_name=run.org_name or None, idempotency_key=f"message-{c.id}", check_suppression=False,
            headers=optouts.headers(unsubscribe) if unsubscribe else None,
        )
    except transport.MailDeferred as exc:
        error = (str(exc) or exc.__class__.__name__)[:300]
        if c.attempts >= pipeline.max_tries():
            await _record_message_row(db, run, c, dict(status=DeliveryStatus.dead, error=f"gave up after {c.attempts} tries: {error}"[:400], next_attempt_at=None), dead=True)
        else:
            await _record_message_row(db, run, c, dict(status=DeliveryStatus.pending, error=f"will try again: {error}"[:400], next_attempt_at=pipeline.now() + pipeline.backoff(c.attempts)))
        logger.warning("message %s to %s deferred (try %d): %s", run.message_id, reg.id, c.attempts, error)
        return
    except Exception as exc:
        error = (str(exc) or exc.__class__.__name__)[:400]
        logger.warning("message %s to %s failed: %s", run.message_id, reg.id, error)
        await _record_message_row(db, run, c, dict(status=DeliveryStatus.failed, error=error, next_attempt_at=None))
        return
    response = response or {}
    await _record_message_row(
        db, run, c,
        dict(status=DeliveryStatus.sent, provider_id=response.get("MessageId"), sent_at=pipeline.now(), error=None, next_attempt_at=None),
        attempt={"provider": response.get("Provider"), "provider_id": response.get("MessageId"), "address": suppression.normal(reg.email)},
    )


async def finish_message(db: pipeline.Db, message_id) -> Optional[Messages]:
    """The message's counts as they stand, and SENT once nothing is left to send."""
    async with db.tx() as s:
        counts = dict(
            (await s.execute(select(MessageDeliveries.status, func.count()).where(MessageDeliveries.message_id == message_id).group_by(MessageDeliveries.status))).all()
        )
        values = dict(
            sent_count=counts.get(DeliveryStatus.sent, 0),
            failed_count=counts.get(DeliveryStatus.failed, 0) + counts.get(DeliveryStatus.dead, 0),
            skipped_count=counts.get(DeliveryStatus.skipped, 0),
        )
        if not any(counts.get(st, 0) for st in UNFINISHED):
            values["status"] = MessageStatus.SENT
        await s.execute(update(Messages).where(Messages.id == message_id).values(**values).execution_options(synchronize_session=False))
        return await s.get(Messages, message_id, populate_existing=True)


#: How often a long send writes its counts back, for the messages page.
PROGRESS_EVERY = 3.0


async def _run_message(message_id, session=None) -> Optional[Messages]:
    db = deliveries._db(session)
    run = await _message_run(db, message_id)
    if run is None:
        return None
    last = time.monotonic()

    async def claim(n: int):
        nonlocal last
        if time.monotonic() - last >= PROGRESS_EVERY:
            last = time.monotonic()
            await finish_message(db, message_id)
        return await _claim_message_rows(db, message_id, n)

    await pipeline.pump(claim, lambda c: _handle_message_row(db, run, c), release=lambda claims: _release_message_rows(db, claims))
    return await finish_message(db, message_id)


async def run_message(message_id) -> None:
    """The background entry point for one message. A message already being
    sent in this process is waited for, not sent again."""
    await pipeline.run(("message", message_id), lambda: _run_message(message_id))


def start_job(message_id) -> None:
    """Send the message in the background, without waiting for it."""
    pipeline.spawn(("message", message_id), lambda: _run_message(message_id))


@jobs.handler("emails.send_message", max_attempts=6, timeout=3600.0, concurrency=2)
async def _message_job(payload: dict) -> None:
    """Send what is left of one message. Each guest's copy is claimed before
    it goes, so the job running twice, or beside the resumer, mails nobody
    twice; a message cut off by a deploy is finished by the next run."""
    await run_message(uuid.UUID(str(payload["message_id"])))


async def enqueue_send(session, message_id) -> None:
    """The message's sending, as a job after the caller's commit: one waiting
    or running job per message (the resumer asks every minute)."""
    await jobs.enqueue(session, "emails.send_message", {"message_id": str(message_id)}, dedupe_key=f"emails:message:{message_id}")


async def resume_messages(session, now: Optional[datetime] = None) -> dict:
    """The minute sweep's look at messages: put back the claims of workers
    that died, give up on rows tried too often, finish what was cut off --
    a timed reminder stopped by a deploy among them -- and leave alone what
    is now too late to be worth sending. Starts jobs; sends nothing here."""
    now = now or pipeline.now()
    db = deliveries._db(session)
    stale = (
        await db.execute(
            update(MessageDeliveries)
            .where(MessageDeliveries.status == DeliveryStatus.sending, MessageDeliveries.claimed_at < now - pipeline.STALE_CLAIM)
            .values(status=DeliveryStatus.pending, claimed_at=None, next_attempt_at=now, updated_at=now)
            .returning(MessageDeliveries.id)
            .execution_options(synchronize_session=False)
        )
    ).all()
    gave_up = (
        await db.execute(
            update(MessageDeliveries)
            .where(MessageDeliveries.status == DeliveryStatus.pending, MessageDeliveries.attempts >= pipeline.max_tries())
            .values(status=DeliveryStatus.dead, error=f"gave up after {pipeline.max_tries()} tries", updated_at=now)
            .returning(MessageDeliveries.message_id)
            .execution_options(synchronize_session=False)
        )
    ).all()
    if gave_up:
        async with db.tx() as s:
            events = (await s.execute(select(Events).join(Messages, Messages.event_id == Events.id).where(Messages.id.in_({m for (m,) in gave_up})))).scalars().unique().all()
            for event in events:
                await pipeline.alert_dead(s, event_id=event.id, club_id=event.club_id, event_name=event.name, what="message", error="its worker stopped every time it was tried")
    unfinished = (await db.execute(select(Messages.id, Messages.created_at).where(Messages.status == MessageStatus.SENDING))).all()
    started = late = 0
    for message_id, created_at in unfinished:
        if created_at < now - RESUME_WINDOW:
            await db.execute(
                update(MessageDeliveries)
                .where(MessageDeliveries.message_id == message_id, MessageDeliveries.status.in_(UNFINISHED))
                .values(status=DeliveryStatus.failed, error="not sent: too late to send by the time it could be — send it again if it still matters", claimed_at=None, updated_at=now)
                .execution_options(synchronize_session=False)
            )
            await finish_message(db, message_id)
            late += 1
        elif not pipeline.running(("message", message_id)):
            async with db.tx() as s:
                await enqueue_send(s, message_id)
            started += 1
    return {"stale": len(stale), "dead": len(gave_up), "started": started, "late": late}


async def list_messages(session, event: Events, *, page: int = 1, page_size: int = 20, order: Optional[str] = None, kind: Optional[str] = None) -> dict:
    """The event's messages, newest first (ix_messages_event_created); test
    sends are never listed. `kind`: only BROADCAST or only TEMPLATE."""
    base = select(Messages).where(Messages.event_id == event.id, Messages.kind != MessageKind.TEST)
    if kind:
        base = base.where(Messages.kind == MessageKind(kind))
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    page = max(1, page)
    page_size = max(1, min(page_size, 100))
    ordering = (Messages.created_at.asc(), Messages.id.asc()) if order == "asc" else (Messages.created_at.desc(), Messages.id.desc())
    rows = list(await session.scalars(base.order_by(*ordering).limit(page_size).offset((page - 1) * page_size)))
    return {"items": rows, "total": total, "page": page, "page_size": page_size}


async def outcome_counts(session, message_ids: list) -> dict:
    """{message_id: (delivered, bounced)} for one page of messages (E4):
    delivered counts delivered or read, bounced counts bounced or
    complained. One grouped read on ix_message_deliveries' message_id."""
    from app.api.deliveries.models import DeliveryOutcome as O

    if not message_ids:
        return {}
    rows = (await session.execute(
        select(
            MessageDeliveries.message_id,
            func.count().filter(MessageDeliveries.outcome.in_((O.delivered, O.read))),
            func.count().filter(MessageDeliveries.outcome.in_((O.bounced, O.complained))),
        ).where(MessageDeliveries.message_id.in_(message_ids)).group_by(MessageDeliveries.message_id)
    )).all()
    return {mid: (int(d), int(b)) for mid, d, b in rows}


async def message_of(session, event: Events, message_id) -> Messages:
    msg = await session.scalar(select(Messages).where(Messages.id == message_id, Messages.event_id == event.id))
    if msg is None:
        raise CustomHTTPException(404, message="Message not found")
    return msg


async def message_deliveries(session, msg: Messages, *, problem: bool = False, search: Optional[str] = None, page: int = 1, page_size: int = 50) -> dict:
    from app.api.approvals.models import RegistrationRequests as RR

    base = (
        select(MessageDeliveries, EventRegistrationsLink, RR)
        .outerjoin(EventRegistrationsLink, EventRegistrationsLink.id == MessageDeliveries.registration_id)
        .outerjoin(RR, RR.id == MessageDeliveries.request_id)
        .where(MessageDeliveries.message_id == msg.id)
    )
    if problem:
        base = base.where(MessageDeliveries.status.in_((DeliveryStatus.failed, DeliveryStatus.dead, DeliveryStatus.skipped)))
    if search:
        pat = f"%{search}%"
        base = base.where(EventRegistrationsLink.full_name.ilike(pat) | EventRegistrationsLink.email.ilike(pat) | EventRegistrationsLink.ticket_id.ilike(pat)
                          | RR.full_name.ilike(pat) | RR.email.ilike(pat))
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    page = max(1, page)
    page_size = max(1, min(page_size, 200))
    rows = (await session.execute(base.order_by(func.coalesce(EventRegistrationsLink.full_name, RR.full_name)).limit(page_size).offset((page - 1) * page_size))).all()
    items = [
        {
            "registration_id": reg.id if reg else None, "request_id": req.id if req else None,
            "name": (reg.full_name if reg else req.full_name) or "", "email": (reg.email if reg else req.email) or None,
            "ticket_id": reg.ticket_id if reg else None,
            "channel": d.channel.value, "status": deliveries.shown(d.status).value, "error": d.error, "sent_at": d.sent_at,
        }
        for d, reg, req in rows
    ]
    return {"deliveries": items, "total": total, "page": page, "page_size": page_size}


def message_out(msg: Messages, created_by_name: Optional[str] = None) -> dict:
    return {
        "id": msg.id, "kind": msg.kind.value, "template_id": msg.template_id, "scheduled": msg.scheduled, "subject": msg.subject,
        "body": msg.body or "", "audience": msg.audience, "roles": msg.roles or [], "channels": msg.channels or [], "status": msg.status.value,
        "recipients": msg.recipients, "sent_count": msg.sent_count, "failed_count": msg.failed_count, "skipped_count": msg.skipped_count,
        "created_at": msg.created_at, "created_by_name": created_by_name,
    }


def template_out(tpl: EmailTemplates) -> dict:
    return {
        **fields_of(tpl).model_dump(by_alias=True), "id": tpl.id, "clubId": tpl.club_id, "eventId": tpl.event_id, "stage": tpl.stage.value,
        "version": tpl.version or 1, "sourceId": tpl.source_id, "createdAt": tpl.created_at, "updatedAt": tpl.updated_at,
    }


# --- the ticket email -------------------------------------------------------------


async def invite_for(session, event: Events) -> Optional[dict]:
    """The event's designed ticket email as a send needs it -- subject,
    design, files, brand -- or None when the club switched it off (the plain
    ticket email goes then). Every event has one, copied from the club's
    library the first time it is needed. The ticket itself is always
    attached: that is what the email is for."""
    if event.club_id is None:
        return None
    tpl = await session.scalar(select(EmailTemplates).where(EmailTemplates.event_id == event.id, EmailTemplates.stage == EmailStage.INVITE))
    if tpl is None:
        templates = await ensure_event_templates(session, event)
        tpl = next((t for t in templates if t.stage is EmailStage.INVITE), None)
    if tpl is None or not tpl.enabled:
        return None
    fields = fields_of(tpl)
    return {
        "subject": fields.subject,
        "design": fields.design,
        "attachments": EmailAttachments(ticket_pdf=True, certificate_pdf=fields.attachments.certificate_pdf),
        "brand": await brand_primary(session, event),
        "logo_url": logo_url_of(event),
    }


# --- the request emails -------------------------------------------------------------


async def request_template(session, club_id: Optional[int], stage: EmailStage, event_id: Optional[int] = None) -> EmailTemplateFields:
    """One of the request emails as it goes for this event: the event's own
    copy (app/api/emails/review.py), else the club's library row, else
    MyOtherApp's default when the club has none yet. Read only: the library
    row is made when the club opens its library. Every sender passes the
    event."""
    if event_id is not None:
        own = await session.scalar(
            select(EmailTemplates).where(EmailTemplates.event_id == event_id, EmailTemplates.stage == stage).limit(1)
        )
        if own is not None:
            return request_fixed(fields_of(own), stage)
    if club_id is not None:
        tpl = await session.scalar(
            select(EmailTemplates).where(
                EmailTemplates.club_id == club_id, EmailTemplates.event_id.is_(None), EmailTemplates.stage == stage,
            ).limit(1)
        )
        if tpl is not None:
            return request_fixed(fields_of(tpl), stage)
    return email_starter(stage.value)


async def request_ticket_for(session, event: Events) -> dict:
    """The ticket email of someone the club confirmed (a registration that
    came from a request): the club's "Confirmed · ticket" email, shaped as
    `invite_for`'s, ticket attached."""
    fields = await request_template(session, event.club_id, EmailStage.REQUEST_APPROVED, event_id=event.id)
    return {
        "subject": fields.subject,
        "design": fields.design,
        "attachments": EmailAttachments(ticket_pdf=True, certificate_pdf=False),
        "brand": await brand_primary(session, event),
        "logo_url": logo_url_of(event),
    }


async def compose_invite(session, event: Events, reg: EventRegistrationsLink, invite: dict, *, cache: Optional[dict] = None) -> Outgoing:
    return await compose(
        session, event, reg, invite["subject"], invite["design"], invite["attachments"], brand=invite["brand"], logo_url=invite["logo_url"], cache=cache,
    )


async def invite_email(session, reg: EventRegistrationsLink, event: Events) -> Optional[Outgoing]:
    """The designed ticket email for one guest, or None when it is switched off."""
    invite = await invite_for(session, event)
    return None if invite is None else await compose_invite(session, event, reg, invite)


# --- timers -----------------------------------------------------------------------


def due_query(now: datetime):
    """The enabled timed emails whose instant fell in the last SWEEP_GRACE,
    on events not deleted. An index range read of email_templates.due_at
    (ix_email_templates_due): the rows that can be due now and no others,
    however many events have journey emails. It used to read every timed
    email ever enabled, past events' included, and decide in Python: 72 s a
    minute at 40,000 events, on a web worker's event loop."""
    return (
        select(EmailTemplates, Events)
        .join(Events, Events.id == EmailTemplates.event_id)
        .options(joinedload(Events.club), selectinload(Events.cohost_clubs))
        .where(
            EmailTemplates.enabled == True,  # noqa: E712
            EmailTemplates.due_at.isnot(None),
            EmailTemplates.due_at >= now - SWEEP_GRACE,
            EmailTemplates.due_at <= now,
            Events.is_deleted == False,  # noqa: E712
        )
        .order_by(EmailTemplates.due_at)
    )


async def _due_again(session, tpl_id: int, event_id: int):
    """One timed email and its event read again, loaded as due_query loads
    them: after a rollback expired the ones the sweep had. None when gone."""
    return (await session.execute(
        select(EmailTemplates, Events)
        .join(Events, Events.id == EmailTemplates.event_id)
        .options(joinedload(Events.club), selectinload(Events.cohost_clubs))
        .where(EmailTemplates.id == tpl_id, Events.id == event_id)
    )).unique().first()


async def sweep(session, now: Optional[datetime] = None) -> int:
    """Queue every timed journey email that has come due and not yet gone,
    each with the job that sends it (start_message). Once per template, ever:
    the message row is the record -- and a message cut off half-sent is
    finished by the resumer, not sent again. Sends nothing itself, so one big
    reminder never holds up the sweep (or anyone else's reminder) while it
    goes. Returns how many it queued.

    One that cannot be queued is rolled back, logged by its id, and tried
    again next minute; the ones after it still go. A rollback expires every
    row the session holds, so the loop carries ids and reads a template and
    its event again whenever they were expired. It used to read the expired
    rows: every timed email due after a failing one waited until that one
    left the window, two days later."""
    now = now or datetime.now(timezone.utc)
    queued: list = []
    failed: list[int] = []
    # The session is the sweep's until it is done with it; the jobs start after.
    async with pipeline.session_lock(session):
        rows = [(tpl.id, event.id, tpl, event) for tpl, event in (await session.execute(due_query(now))).unique().all()]
        for tpl_id, event_id, tpl, event in rows:
            try:
                if inspect(tpl).expired_attributes or inspect(event).expired_attributes:
                    again = await _due_again(session, tpl_id, event_id)
                    if again is None:
                        continue
                    tpl, event = again
                if tpl.stage is EmailStage.REMINDER and event.is_online:
                    # Batch 18: an online event's reminder goes an hour before,
                    # in its own words (app/api/events/online_reminder.py).
                    continue
                # The stored instant chose the row; the rule itself still decides.
                due = due_at(event, fields_of(tpl).trigger)
                if due is None or due > now or due < now - SWEEP_GRACE:
                    continue
                already = await session.scalar(select(func.count()).select_from(Messages).where(Messages.template_id == tpl_id, Messages.scheduled == True))  # noqa: E712
                if already:
                    continue
                msg = await send_template(session, event, tpl, scheduled=True)
                queued.append(msg.id)
            except Exception:  # noqa: BLE001
                # One email that cannot go must not hold up the others.
                logger.exception("timed email %s on event %s could not be queued", tpl_id, event_id)
                failed.append(tpl_id)
                await session.rollback()
    if failed:
        logger.warning("timed email sweep: %d queued, %d could not be (templates %s)", len(queued), len(failed), failed)
    return len(queued)


async def whatsapp_reminders(session, now: Optional[datetime] = None) -> int:
    """The day-before WhatsApp reminders come due (deliveries.queue_reminders),
    on the same minute as the timed emails. Nothing when WhatsApp is not
    configured; a failure is logged, never the sweep's."""
    try:
        return await deliveries.queue_reminders(session, now)
    except Exception:  # noqa: BLE001
        logger.exception("WhatsApp reminders could not be queued")
        await session.rollback()
        return 0


async def online_reminders(session, now: Optional[datetime] = None) -> int:
    """Batch 18: the hour-before reminders of online events (email and push),
    on the same minute. A failure is logged, never the sweep's."""
    from app.api.events import online_reminder

    try:
        return await online_reminder.sweep(session, now)
    except Exception:  # noqa: BLE001
        logger.exception("online reminders could not be queued")
        await session.rollback()
        return 0


async def follower_digests(session, now: Optional[datetime] = None) -> Optional[dict]:
    """Batch 19: the day's follower digest planned, once a day from 09:00 in
    India (app/api/follower_digest). A failure is logged, never the sweep's."""
    from app.api.follower_digest import service as digest

    try:
        return await digest.plan_if_due(session, now)
    except Exception:  # noqa: BLE001
        logger.exception("the follower digest could not be planned")
        await session.rollback()
        return None


async def resume(session, now: Optional[datetime] = None) -> dict:
    """Everything left half-done by a process that stopped: deliveries and
    messages. (The after-commit mails that must go are jobs now, and a job
    left by a stopped process is taken again when its lease runs out.) Each
    part on its own, so one that fails does not keep the other from running."""
    out: dict = {}
    from app.api.emails import review

    for name, part in (
        ("deliveries", lambda: deliveries.resume(session, now)),
        ("messages", lambda: resume_messages(session, now)),
        ("review_resends", lambda: review.resume(session, now)),
    ):
        try:
            out[name] = await part()
        except Exception:  # noqa: BLE001
            logger.exception("resuming %s failed", name)
            await session.rollback()
    return out


async def sweep_loop(interval: int = 60) -> None:
    """Runs for the life of the process. One worker at a time queues the
    timed emails and resumes what was left half-done: the one holding the
    sweep's advisory lock, taken on a connection of its own (app.db.locks).
    The sending itself happens in jobs, beside the loop."""
    await asyncio.sleep(5)
    while True:
        try:
            async with deliveries.session_scope() as session:
                async with singleton(session, SWEEP_LOCK) as mine:
                    if mine:
                        n = await sweep(session)
                        if n:
                            logger.info("email sweep queued %d timed email(s)", n)
                        o = await online_reminders(session)
                        if o:
                            logger.info("email sweep queued %d online reminder(s)", o)
                        d = await follower_digests(session)
                        if d:
                            logger.info("email sweep planned the follower digest for %s", d["day"])
                        w = await whatsapp_reminders(session)
                        if w:
                            logger.info("email sweep queued %d WhatsApp reminder(s)", w)
                        resumed = await resume(session)
                        if any(v for part in resumed.values() for v in (part.values() if isinstance(part, dict) else [part])):
                            logger.info("email sweep resumed %s", resumed)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("email sweep failed")
        await asyncio.sleep(interval)


def context(event, *, brand: str) -> dict:
    from app.core.layout.tokens import TICKET_TOKENS

    return {
        # The request emails' own carry `stages`: the ones they may be used in.
        "tokens": [*TICKET_TOKENS, *EMAIL_ONLY_TOKENS, *REQUEST_TOKENS],
        "sample_values": sample_values(event),
        "brand_primary": brand,
        "logo_url": logo_url_of(event),
        "event_icon_url": poster_url(event),
        "stages": EMAIL_STAGE_META,
        "blocks": EMAIL_BLOCK_META,
    }


# Batch 21 (G79): the WhatsApp copy of an event message; imported here so its job is registered.
from app.api.emails import whatsapp_channel  # noqa: E402,F401
