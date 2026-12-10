"""An online event's reminder, an hour before (batch 18, owner decision 10 Dec).

For an online event (`events.is_online`), every guest holding a good ticket
gets, LEAD before the start:
- an email in online words (app.core.mail.starters.online_reminder): when it
  starts, on which platform, and a button to their own ticket page, where the
  joining link shows from 15 minutes before the start (batch 17);
- a push (`event_reminder`) to the app users among them.

It replaces the event's "doors are open" reminder (the REMINDER journey
email, 30 minutes before by default): the minute sweep leaves an online
event's REMINDER alone (emails.service.sweep). A venue event keeps its own.

**Once per event, and so once per guest.** The email is a message of the
event's REMINDER template (scheduled), as the timed journey emails are: the
sweep queues it only when that template has no scheduled message yet, and the
message's deliveries are one per registration (its unique key) and claimed
before each send (the send queue: a job run twice or after a restart mails
nobody twice). The push's inbox rows are written once per person and event
(`once`), in the same transaction as the message, and its job is one per
event (dedupe key).

**Who.** The CONFIRMED audience (a registration not cancelled; paid, or the
event is free) with an address that has not bounced. As each email goes its
ticket is checked again (emails.service._ticket_problem): revoked, cancelled
or unpaid tickets, and an event called off since, are skipped. The push goes
to the same people with an account, their ticket not revoked.

**When.** The sweep looks every minute for online events starting in the
next LEAD (published or live, not deleted: ix_events_shown_start). An event
made online, or registered for, inside the hour is still reminded if the
sweep finds it before the start; nothing goes once the event has started.

**Switched off.** A club that switched the event's reminder email off gets
neither the email nor the push.

**The join link.** The email links to the ticket page, not the meeting: see
docs/scale/BATCH18.md ("Why the ticket page").
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select, text
from sqlalchemy.orm import joinedload, selectinload

from app.api.emails.models import EmailStage, MessageKind, Messages
from app.api.events.models import EventRegistrationsLink, Events
from app.api.events.online import platform_of

logger = logging.getLogger(__name__)

LEAD = timedelta(hours=1)
PUSH_TYPE = "event_reminder"


def due_query(now: datetime):
    """Online events starting within LEAD from now, shown (published or live),
    not deleted: a range read of ix_events_shown_start. The predicate is
    written out so the partial index matches whatever the plan."""
    return (
        select(Events)
        .options(joinedload(Events.club), selectinload(Events.cohost_clubs))
        .where(
            text("NOT events.is_deleted AND events.status IN ('published', 'live')"),
            Events.event_datetime > now, Events.event_datetime <= now + LEAD,
            Events.is_online == True,  # noqa: E712
            Events.club_id.isnot(None),
        )
        .order_by(Events.event_datetime)
    )


def _push_audience(event: Events):
    """The app users among the guests a reminder is for: registered (not
    cancelled), ticket not revoked, paid or the event is free; an account,
    not a guest's."""
    from app.api.users.models import Users, UserTypes

    reg = EventRegistrationsLink
    q = (
        select(reg.user_id)
        .join(Users, Users.id == reg.user_id)
        .where(
            reg.event_id == event.id, reg.is_deleted == False, reg.ticket_revoked_at.is_(None),  # noqa: E712
            Users.is_deleted == False, Users.user_type != UserTypes.guest,  # noqa: E712
        )
    )
    if event.has_fee:
        q = q.where(reg.is_paid == True)  # noqa: E712
    return q.distinct()


def _time(event: Events) -> str:
    from app.api.events.documents import EVENT_TIMEZONE
    from app.core.layout.tokens import format_event_time

    return format_event_time(event.event_datetime, EVENT_TIMEZONE, hour12=True)


def push_words(event: Events) -> tuple[str, str]:
    platform = platform_of(event.url)
    where = f"online on {platform}" if platform else "online"
    return "Starting in an hour", f"{event.name} starts at {_time(event)}, {where}. Open your ticket for the joining link."


async def queue(session, event: Events) -> Optional[Messages]:
    """The reminder of one event, if it has not gone: the email's message
    and the push, in one transaction. None when already sent or switched off."""
    from app.api.emails import service as emails
    from app.core.mail.schema import EmailAttachments, EmailAudience, EmailDesign
    from app.core.mail.starters import online_reminder
    from app.core.notifications import fanout

    templates = await emails.ensure_event_templates(session, event)
    tpl = next((t for t in templates if t.stage is EmailStage.REMINDER), None)
    if tpl is None or not tpl.enabled:
        return None
    already = await session.scalar(
        select(func.count()).select_from(Messages).where(Messages.template_id == tpl.id, Messages.scheduled == True)  # noqa: E712
    )
    if already:
        return None
    theme = emails.fields_of(tpl).design.theme.model_dump(by_alias=True)
    words = online_reminder(platform_of(event.url), bool((event.url or "").strip()), theme)
    design = EmailDesign.model_validate(words["design"])

    title, body = push_words(event)
    key = fanout.line_key(PUSH_TYPE, "online", event.id)
    data = fanout.with_line({"type": PUSH_TYPE, "event_id": str(event.id)}, key)
    told = await fanout.insert_for_audience(
        session, _push_audience(event), title=title, description=body, type=PUSH_TYPE, data=data,
        from_club_id=event.club_id, event_id=event.id, once=True, line_key=key,
    )
    if told:
        await fanout.enqueue_push(session, type=PUSH_TYPE, event_id=event.id, title=title, body=body, data=data)
    # Commits the message, its deliveries, its send job and the push together.
    return await emails.start_message(
        session, event, kind=MessageKind.TEMPLATE, subject=words["subject"], design=design, attachments=EmailAttachments(),
        audience=EmailAudience(who="CONFIRMED"), template=tpl, scheduled=True,
    )


async def sweep(session, now: Optional[datetime] = None) -> int:
    """Queue the reminders that have come due. One event that fails is rolled
    back and logged; the others still go, and it is tried next minute."""
    from app.api.deliveries import pipeline

    now = now or datetime.now(timezone.utc)
    queued = 0
    async with pipeline.session_lock(session):
        ids = [e.id for e in (await session.scalars(due_query(now))).unique().all()]
        for event_id in ids:
            try:
                event = await session.scalar(
                    select(Events).options(joinedload(Events.club), selectinload(Events.cohost_clubs)).where(Events.id == event_id)
                    .execution_options(populate_existing=True)
                )
                if event is None or await queue(session, event) is None:
                    continue
                queued += 1
            except Exception:  # noqa: BLE001
                logger.exception("online reminder for event %s could not be queued", event_id)
                await session.rollback()
    return queued
