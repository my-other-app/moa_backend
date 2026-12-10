"""A live update on WhatsApp and email too, and how each update did (batch 13,
Figma F4.7 and the messages list).

"Reaches people with a ticket on the fastest channel each one has": an
update always goes to the app (its banner, an inbox line, a push to the
phones that take pushes from the club, as before). With `channels` naming
"whatsapp" and/or "email", the people in the audience the push did not reach
get it once more, on the first of these they can take:

- WhatsApp, when they opted in, have a number that is not known to bounce,
  and the platform's sender is set up (metered as "update", as the
  cancellation is: app/api/message_quota);
- else email, to an address that is real (not a walk-up's placeholder) and
  not known to bounce: one broadcast message of the event (the club's email
  credits), its deliveries the people picked.

Both go from a job (CHANNELS_JOB) after the update is committed, never in
the request, each person once (WhatsApp claims a guest_notices row
`update:{id}`; the email is one message per update, by client_ref).

`stats` reads, for a page of updates: the app's inbox lines and how many
were read (the push's read rate), WhatsApp sent and failed, and the email's
delivered and bounced. The platform's WhatsApp sender reports no read
receipts, so `read.whatsapp` is null.
"""
from __future__ import annotations

import logging
import uuid
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.events.models import EventRegistrationsLink, Events
from app.api.live.models import LiveUpdates
from app.core import jobs

logger = logging.getLogger(__name__)

PUSH, WHATSAPP, EMAIL = "push", "whatsapp", "email"
CHANNELS = (PUSH, WHATSAPP, EMAIL)
CHANNELS_JOB = "live.update_channels"
_NS = uuid.UUID("6d1f3c52-1b0e-4f3a-9a52-13b0c2f1a7e4")


def message_ref(update_id) -> uuid.UUID:
    return uuid.uuid5(_NS, f"update:{update_id}")


def clean(channels) -> Optional[list[str]]:
    """The channels as kept: push first, each once; None for push only."""
    picked = [c for c in CHANNELS if c in set(channels or ())]
    if not picked or picked == [PUSH]:
        return None
    return [PUSH] + [c for c in picked if c != PUSH]


def split(regs: list, told: set[int], channels: Optional[list[str]]) -> dict[str, list]:
    """{"push": [...], "whatsapp": [...], "email": [...], "none": [...]}: the
    registrations of the audience, each on the first channel it can take."""
    from app.api.checkins.service import WALKUP_DOMAIN
    from app.core import whatsapp

    allowed = set(channels or (PUSH,))
    wa_on = WHATSAPP in allowed and whatsapp.configured()
    out: dict[str, list] = {PUSH: [], WHATSAPP: [], EMAIL: [], "none": []}
    for reg in regs:
        if reg.user_id is not None and int(reg.user_id) in told:
            out[PUSH].append(reg)
        elif wa_on and reg.whatsapp_opt_in and reg.wa_bounced_at is None and whatsapp.normalise(reg.phone)[0] is not None:
            out[WHATSAPP].append(reg)
        elif EMAIL in allowed and reg.email and not reg.email.endswith("@" + WALKUP_DOMAIN) and reg.email_bounced_at is None:
            out[EMAIL].append(reg)
        else:
            out["none"].append(reg)
    return out


async def enqueue(session, row: LiveUpdates, parts: dict[str, list]) -> None:
    """The WhatsApp and email part of a sent update, as a job (the caller commits)."""
    if not parts[WHATSAPP] and not parts[EMAIL]:
        return
    await jobs.enqueue(session, CHANNELS_JOB, {
        "update_id": str(row.id), "event_id": row.event_id,
        "whatsapp": [str(r.id) for r in parts[WHATSAPP]], "email": [str(r.id) for r in parts[EMAIL]],
    }, dedupe_key=f"live:update-channels:{row.id}")


@jobs.handler(CHANNELS_JOB, max_attempts=4, timeout=300.0)
async def _channels_job(p: dict) -> None:
    async with jobs.scope() as session:
        await send(session, p)


async def send(session, p: dict) -> None:
    from sqlalchemy.orm import joinedload

    row = await session.get(LiveUpdates, uuid.UUID(p["update_id"]))
    event = await session.scalar(select(Events).options(joinedload(Events.club)).where(Events.id == int(p["event_id"])))
    if row is None or event is None:
        return
    failed = False
    if p.get("whatsapp"):
        try:
            await _whatsapp(session, event, row, [uuid.UUID(x) for x in p["whatsapp"]])
        except Exception:  # noqa: BLE001 - the email part still goes; the job runs again
            logger.exception("update %s: the WhatsApp part failed", row.id)
            await session.rollback()
            failed = True
    if p.get("email"):
        row = await session.get(LiveUpdates, uuid.UUID(p["update_id"]))
        await _email(session, event, row, [uuid.UUID(x) for x in p["email"]])
    if failed:
        raise RuntimeError("the update's WhatsApp part did not all go")


async def _whatsapp(session, event: Events, row: LiveUpdates, reg_ids: list) -> None:
    from app.api.club_ops.models import GuestNotices
    from app.core import whatsapp

    ref = f"update:{row.id}"
    club = event.club.name if event.club is not None else "The organisers"
    text = row.text
    regs = list((await session.scalars(select(EventRegistrationsLink).where(EventRegistrationsLink.id.in_(reg_ids)))).all())
    table = GuestNotices.__table__
    from app.api.live.service import now_utc

    for reg in regs:
        claimed = (await session.execute(
            pg_insert(table).values(ref=ref, event_id=event.id, registration_id=reg.id, channel=WHATSAPP, status="sending",
                                    created_at=now_utc(), updated_at=now_utc())
            .on_conflict_do_nothing(constraint="uq_guest_notices_ref_registration_channel").returning(table.c.id)
        )).scalar_one_or_none()
        await session.commit()
        if claimed is None:
            continue
        status, error, provider_id = "sent", None, None
        try:
            answer = await whatsapp.send(
                reg.phone, whatsapp.event_update(name=reg.full_name or "", club=club, event=event.name, update=text),
                meter={"club_id": event.club_id, "kind": "update", "ref": f"{ref}:{reg.id}"},
            )
            provider_id = (answer or {}).get("MessageId")
        except whatsapp.Undeliverable as exc:
            status, error = "skipped", str(exc)[:300]
        except Exception as exc:  # noqa: BLE001 - recorded, not sent again
            status, error = "failed", (str(exc) or exc.__class__.__name__)[:300]
        got = await session.get(GuestNotices, claimed)
        got.status, got.error, got.provider_id = status, error, provider_id
        await session.commit()


async def _email(session, event: Events, row: LiveUpdates, reg_ids: list) -> None:
    from app.api.emails import service as emails
    from app.api.emails.models import MessageKind
    from app.core.mail.schema import EmailAttachments, EmailAudience

    body = f"{row.text}\n\n— {event.club.name if event.club is not None else 'The organisers'}, {event.name}"
    design = await emails.design_for_broadcast(session, event, body, None)
    # The picked people, however many (the schema's 500 is for a club's own pick).
    audience = EmailAudience.model_construct(who="ALL", roles=[], registration_ids=list(reg_ids))
    msg = await emails.start_message(
        session, event, kind=MessageKind.BROADCAST, subject=f"Update: {event.name}"[:200], design=design,
        attachments=EmailAttachments(), audience=audience, body=body, client_ref=message_ref(row.id), created_by=row.sent_by,
    )
    row = await session.get(LiveUpdates, row.id)
    if row.email_message_id is None:
        row.email_message_id = msg.id
        await session.commit()


async def on_phones(session, user_ids) -> set[int]:
    """Of `user_ids` (the push's people), those signed in to the app on a
    phone: the ones the push reaches. The rest are for WhatsApp or email."""
    from app.api.users.app_use import on_app
    from app.api.users.models import Users

    ids = sorted({int(u) for u in user_ids or ()})
    if not ids:
        return set()
    return {int(u) for u in (await session.scalars(select(Users.id).where(Users.id.in_(ids), on_app(Users.id)))).all()}


async def reach(session, event: Events, regs: list, told: list[int], channels: Optional[list[str]]) -> dict:
    """What a send would reach now, per channel: {push, whatsapp, email, none}."""
    parts = split(regs, await on_phones(session, told), clean(channels) or [PUSH])
    return {k: len(v) for k, v in parts.items()}


async def stats(session, event: Events, rows: list[LiveUpdates]) -> dict:
    """{update id: {read: {app, whatsapp, rate_pct}, app_lines, whatsapp: {sent,
    failed}, email: {delivered, bounced}, bounced}} for a page of updates: one
    grouped read of the inbox lines, one of the WhatsApp notices, one of the
    emails' deliveries."""
    from app.api.club_ops.models import GuestNotices
    from app.api.emails.service import outcome_counts
    from app.api.live.service import UPDATE_TYPE
    from app.api.notifications.models import NotificationStatus, Notifications

    if not rows:
        return {}
    keys = {f"live-update:{r.id}": r.id for r in rows}
    push_id = Notifications.data["push_id"].as_string()
    lines = {keys[k]: (int(n), int(read)) for k, n, read in (await session.execute(
        select(push_id, func.count(), func.count().filter(Notifications.status == NotificationStatus.read))
        .where(Notifications.event_id == event.id, Notifications.type == UPDATE_TYPE, Notifications.is_deleted == False,  # noqa: E712
               push_id.in_(list(keys)))
        .group_by(push_id)
    )).all() if k in keys}
    refs = {f"update:{r.id}": r.id for r in rows}
    wa: dict = {}
    for ref, status, n in (await session.execute(
        select(GuestNotices.ref, GuestNotices.status, func.count())
        .where(GuestNotices.event_id == event.id, GuestNotices.channel == WHATSAPP, GuestNotices.ref.in_(list(refs)))
        .group_by(GuestNotices.ref, GuestNotices.status)
    )).all():
        wa.setdefault(refs[ref], {})[status] = int(n)
    mails = await outcome_counts(session, [r.email_message_id for r in rows if r.email_message_id])
    out = {}
    for r in rows:
        n, read = lines.get(r.id, (0, 0))
        w = wa.get(r.id, {})
        delivered, bounced = mails.get(r.email_message_id, (0, 0)) if r.email_message_id else (0, 0)
        out[r.id] = {
            "app_lines": n,
            "read": {"app": read, "whatsapp": None, "rate_pct": round(100 * read / n) if n else None},
            "whatsapp": {"sent": w.get("sent", 0), "failed": sum(v for k, v in w.items() if k not in ("sent", "sending"))},
            "email": {"delivered": delivered, "bounced": bounced},
            "bounced": bounced,
        }
    return out
