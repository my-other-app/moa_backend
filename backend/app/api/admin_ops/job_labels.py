"""What a job is, in words (batch 21, admin S3).

`title(name)`: "Send certificate emails" for `deliveries.send`, from the
table below, else the name made readable ("Follower digest send").
`queue_label(name)`: the family a job belongs to ("Emails", "WhatsApp"...),
by the part of its name before the dot.
`contexts(session, rows)`: a line about what each job was working on, from
its payload: the event's name (one keyed read for the page), how many
people, which day. Payloads are never shown as they are.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select

TITLES = {
    "deliveries.send": "Send tickets or certificates",
    "deliveries.send_ids": "Send one guest's ticket or certificate",
    "emails.send_message": "Send an event message",
    "emails.message_whatsapp": "Send an event message on WhatsApp",
    "emails.review_resend": "Send a review email again",
    "live.update_push": "Push a live update",
    "live.update_channels": "Send a live update by WhatsApp and email",
    "live.event_started": "Tell guests the event is live",
    "notifications.new_event": "Tell followers about a new event",
    "saved_searches.match": "Tell people whose saved search a new event fits",
    "notifications.push": "Send pushes",
    "club_whatsapp.broadcast": "Send a club's WhatsApp broadcast",
    "club_ops.refund": "Refund a cancelled event's payment",
    "club_ops.cancel_follow_up": "Tell guests an event was cancelled",
    "admin_ops.fetch_fees": "Sync Razorpay fees",
    "admin_ops.payout_notice": "Email a club about its payout",
    "follower_digest.plan": "Plan the follower digest",
    "follower_digest.send": "Send the follower digest",
    "reports.outcome_notice": "Tell a report's author and reporters",
    "webhooks.deliver": "Deliver a webhook",
    "webhooks.fanout": "Queue webhooks",
    "closeout.retention": "Clear an event's guest data",
    "registrations.import": "Import guests",
    "support.reply_mail": "Email a support reply",
    "speakers.backfill": "Link speakers to profiles",
}

QUEUES = {
    "deliveries": "Tickets & certificates", "emails": "Emails", "support": "Emails", "platform_mail": "Emails",
    "follower_digest": "Emails", "admin_ops": "Money sync", "payments": "Money sync", "club_ops": "Money sync",
    "club_whatsapp": "WhatsApp", "platform_whatsapp": "WhatsApp", "live": "Live room", "notifications": "Pushes",
    "push": "Pushes", "webhooks": "Webhooks", "reports": "Moderation", "closeout": "Clean-up", "registrations": "Imports",
}


def title(name: str) -> str:
    if name in TITLES:
        return TITLES[name]
    return (name or "Job").replace(".", " ").replace("_", " ").strip().capitalize()


def queue_label(name: str) -> str:
    family = (name or "").split(".", 1)[0]
    return QUEUES.get(family, family.replace("_", " ").capitalize() or "Other")


def _count(payload: dict) -> Optional[int]:
    for key in ("ids", "user_ids", "registration_ids", "whatsapp", "email", "items"):
        v = payload.get(key)
        if isinstance(v, list) and v:
            return len(v)
    return None


async def contexts(session, rows) -> dict:
    """{job id: "DevFest Kochi · 288 guests" | None} for a page of jobs."""
    from app.api.events.models import Events

    event_ids = set()
    for r in rows:
        e = (r.payload or {}).get("event_id")
        if isinstance(e, int) or (isinstance(e, str) and e.isdigit()):
            event_ids.add(int(e))
    names = dict((await session.execute(select(Events.id, Events.name).where(Events.id.in_(event_ids)).execution_options(include_deleted=True))).all()) if event_ids else {}
    out = {}
    for r in rows:
        p = r.payload or {}
        parts = []
        e = p.get("event_id")
        if e is not None and str(e).isdigit() and int(e) in names:
            parts.append(names[int(e)])
        n = _count(p)
        if n:
            parts.append(f"{n} {'person' if n == 1 else 'people'}")
        for key in ("day", "date", "for_date"):
            if isinstance(p.get(key), str):
                parts.append(f"For {p[key]}")
                break
        out[r.id] = " · ".join(parts) or None
    return out
