"""Telling confirmed guests that their event moved (batch 6, A2).

When a published event's start moves by RESCHEDULE_MIN or more before it
starts (events.service.note_reschedule says so), the update enqueues one job
for that change, keyed by the event and its NEW start. The job sends through
the event's own mail queue (emails.start_message: a message, one delivery per
confirmed guest, the send job), with a client_ref made from the same pair, so
a change is mailed once however often the job runs. When the event has moved
again before the job runs, the older job sends nothing: the newer change has
its own job and its own mail. A cancelled, deleted or started event gets none.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.core import jobs

JOB = "events.reschedule_mail"
_NS = uuid.UUID("2b8c1d4e-6f7a-4b3c-9d2e-1a0f5e6c7b8d")


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _key(start: datetime) -> str:
    return _utc(start).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S")


def message_ref(event_id: int, start: datetime) -> uuid.UUID:
    return uuid.uuid5(_NS, f"reschedule:{event_id}:{_key(start)}")


async def enqueue(session, event_id: int, start: datetime, actor_id) -> None:
    """In the update's transaction: the job runs after it commits."""
    await jobs.enqueue(
        session, JOB, {"event_id": event_id, "start": _utc(start).isoformat(), "actor_id": actor_id},
        dedupe_key=f"{JOB}:{event_id}:{_key(start)}",
    )


def _when(dt: datetime) -> str:
    from zoneinfo import ZoneInfo

    local = _utc(dt).astimezone(ZoneInfo("Asia/Kolkata"))
    return local.strftime("%a %d %b · %H:%M").replace(" 0", " ")


def body_of(event, club_name: str, was: datetime | None) -> str:
    parts = [f"{club_name} has moved {event.name} to a new date: {_when(event.event_datetime)} (India time)."]
    if was is not None:
        parts.append(f"It was on {_when(was)}.")
    parts.append("Your place is kept and your ticket still works. If you can no longer come, "
                 "you can cancel from your ticket or write to the organisers.")
    return "\n\n".join(parts)


async def send(session, event_id: int, start: datetime, actor_id=None) -> dict:
    from app.api.closeout.models import EventStatus
    from app.api.emails import service as emails
    from app.api.emails.models import MessageKind
    from app.api.events.models import Events
    from app.core.mail.schema import EmailAttachments, EmailAudience

    event = await session.scalar(select(Events).options(joinedload(Events.club)).where(Events.id == event_id))
    if event is None or event.is_deleted or event.event_datetime is None:
        return {"sent": False, "why": "gone"}
    if event.lifecycle in (EventStatus.draft, EventStatus.cancelled):
        return {"sent": False, "why": "not_published"}
    if _key(event.event_datetime) != _key(start):
        return {"sent": False, "why": "moved_again"}
    if _utc(event.event_datetime) <= datetime.now(timezone.utc):
        return {"sent": False, "why": "started"}
    club_name = event.club.name if event.club is not None else "The organisers"
    body = body_of(event, club_name, event.rescheduled_from)
    design = await emails.design_for_broadcast(session, event, body, None)
    msg = await emails.start_message(
        session, event, kind=MessageKind.BROADCAST, subject=f"New date: {event.name}"[:200], design=design,
        attachments=EmailAttachments(), audience=EmailAudience(who="CONFIRMED"), body=body,
        client_ref=message_ref(event.id, start), created_by=actor_id,
    )
    await session.commit()
    return {"sent": True, "message_id": str(msg.id)}


@jobs.handler(JOB, max_attempts=4, timeout=600.0, priority=jobs.NORMAL, concurrency=1)
async def _job(p: dict) -> None:
    async with jobs.scope() as session:
        await send(session, int(p["event_id"]), datetime.fromisoformat(p["start"]), p.get("actor_id"))
