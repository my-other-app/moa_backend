"""An event message on WhatsApp too (batch 21, G79; club F4.2 "Email · App · WhatsApp").

A message typed in the composer (POST /events/{id}/messages) with
`channels: ["email", "whatsapp"]` goes by email as before, and also on
WhatsApp to the people of its audience who can take one: opted in to
WhatsApp, a number that reads as one and is not known to bounce. It uses
the platform's sender and its approved `event_update` template (the one a
live update uses), so no new Meta template is needed:

    "Hi {name}, {club} has an update about {event}: {update}"

`update` is the message's subject and words as plain text (at most 500
characters; tokens are filled with the guest's first name or left out).

From a job after the message is committed, never in the request; a page of
500 guests at a time, keyset on the registration id. Each person once: a
`guest_notices` row (`message:{id}`, channel whatsapp) is claimed before the
send, so a retried job sends nobody twice. Metered as "update" (a
utility message to the event's own guests, as the live update is).
"""
from __future__ import annotations

import logging
import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.events.models import EventRegistrationsLink, Events
from app.core import jobs

logger = logging.getLogger(__name__)

JOB = "emails.message_whatsapp"
PAGE = 500
EMAIL, WHATSAPP = "email", "whatsapp"

_TOKEN = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
_MARKUP = re.compile(r"<[^>]+>|\*\*|__|\[([^\]]*)\]\([^)]*\)")


def clean(channels) -> list[str]:
    """Email always (the message is an email), then WhatsApp when asked for."""
    picked = set(channels or ())
    return [EMAIL] + ([WHATSAPP] if WHATSAPP in picked else [])


def text_of(subject: str, body: str, name: str = "") -> str:
    """The message as one plain line for the template's `update`."""
    first = (name or "").strip().split(" ")[0]

    def token(m: re.Match) -> str:
        return first if m.group(1) in ("first_name", "name", "full_name", "guest_name") else ""

    words = _MARKUP.sub(lambda m: m.group(1) or "", _TOKEN.sub(token, body or ""))
    words = " ".join(words.split())
    head = " ".join((subject or "").split())
    out = f"{head}: {words}" if head and words else (head or words)
    return out[:500]


def audience_query(event_id: int, audience):
    """The audience's people who can take a WhatsApp."""
    from app.api.emails.service import audience_query as people

    return people(event_id, audience, for_email=False).where(
        EventRegistrationsLink.whatsapp_opt_in == True,  # noqa: E712
        EventRegistrationsLink.wa_bounced_at.is_(None),
        func.coalesce(EventRegistrationsLink.phone, "") != "",
    )


async def reach(session, event: Events, audience) -> int:
    """How many the WhatsApp copy would reach now (before the number check)."""
    from app.core import whatsapp

    if not whatsapp.configured() or getattr(audience, "who", None) == "WAITING_FOR_REVIEW":
        return 0
    return int(await session.scalar(audience_query(event.id, audience).with_only_columns(func.count())) or 0)


async def enqueue(session, msg, audience) -> None:
    """The WhatsApp part of a sent message, as a job (the caller commits)."""
    await jobs.enqueue(session, JOB, {"message_id": str(msg.id), "event_id": msg.event_id, "audience": audience.model_dump(mode="json")},
                       dedupe_key=f"message-whatsapp:{msg.id}")


@jobs.handler(JOB, max_attempts=4, timeout=600.0, concurrency=2, priority=jobs.NORMAL)
async def _job(p: dict) -> None:
    async with jobs.scope() as session:
        await send(session, p)


async def send(session, p: dict) -> dict:
    from sqlalchemy.orm import joinedload

    from app.api.club_ops.models import GuestNotices
    from app.api.emails.models import Messages
    from app.core import whatsapp
    from app.core.mail.schema import EmailAudience

    msg = await session.get(Messages, uuid.UUID(p["message_id"]))
    event = await session.scalar(select(Events).options(joinedload(Events.club)).where(Events.id == int(p["event_id"])))
    if msg is None or event is None or not whatsapp.configured():
        return {"sent": 0}
    audience = EmailAudience.model_construct(**{**EmailAudience().model_dump(), **{k: v for k, v in (p.get("audience") or {}).items()}})
    ref = f"message:{msg.id}"
    club = event.club.name if event.club is not None else "The organisers"
    subject, body = msg.subject or "", msg.body or ""
    table = GuestNotices.__table__
    sent = failed = 0
    after = None
    while True:
        q = audience_query(event.id, audience).order_by(EventRegistrationsLink.id).limit(PAGE)
        if after is not None:
            q = q.where(EventRegistrationsLink.id > after)
        regs = list((await session.scalars(q)).all())
        if not regs:
            break
        after = regs[-1].id
        for reg in regs:
            if whatsapp.normalise(reg.phone)[0] is None:
                continue
            now = func.now()
            claimed = (await session.execute(
                pg_insert(table).values(ref=ref, event_id=event.id, registration_id=reg.id, channel=WHATSAPP, status="sending", created_at=now, updated_at=now)
                .on_conflict_do_nothing(constraint="uq_guest_notices_ref_registration_channel").returning(table.c.id)
            )).scalar_one_or_none()
            await session.commit()
            if claimed is None:
                continue
            status, error, provider_id = "sent", None, None
            try:
                answer = await whatsapp.send(
                    reg.phone, whatsapp.event_update(name=reg.full_name or "", club=club, event=event.name, update=text_of(subject, body, reg.full_name or "")),
                    meter={"club_id": event.club_id, "kind": "update", "ref": f"{ref}:{reg.id}"},
                )
                provider_id = (answer or {}).get("MessageId")
                sent += 1
            except whatsapp.Undeliverable as exc:
                status, error = "skipped", str(exc)[:300]
            except Exception as exc:  # noqa: BLE001 - recorded, not sent again
                status, error = "failed", (str(exc) or exc.__class__.__name__)[:300]
                failed += 1
            got = await session.get(GuestNotices, claimed)
            got.status, got.error, got.provider_id = status, error, provider_id
            await session.commit()
        if len(regs) < PAGE:
            break
    return {"sent": sent, "failed": failed}


async def counts(session, event_id: int, message_ids: list) -> dict:
    """{message id: {sent, failed, skipped}} of the WhatsApp copies, one grouped read."""
    from app.api.club_ops.models import GuestNotices

    if not message_ids:
        return {}
    refs = {f"message:{m}": m for m in message_ids}
    out: dict = {}
    for ref, status, n in (await session.execute(
        select(GuestNotices.ref, GuestNotices.status, func.count())
        .where(GuestNotices.event_id == event_id, GuestNotices.channel == WHATSAPP, GuestNotices.ref.in_(list(refs)))
        .group_by(GuestNotices.ref, GuestNotices.status)
    )).all():
        row = out.setdefault(refs[ref], {"sent": 0, "failed": 0, "skipped": 0})
        key = status if status in ("sent", "skipped") else ("failed" if status != "sending" else None)
        if key:
            row[key] += int(n)
    return out
