"""Batch 22 (club G23): a short link for each hidden ticket type.

The organiser shares "https://myotherapp.in/l/AB12CD34" rather than the
long `/events/{slug}?ticket_type=…&ticket_key=…`. It is a tracking link
(kind `ticket_type`, app/api/links) on the same address the "I'm attending"
posters print (POSTER_LINK_BASE, else PUBLIC_SITE_URL, then `/l/<code>`):
the website forwards /l/<code> to the API, which counts the click and
lands on the event page with the type and its key (links.service.destination).
So it also shows on the club's Tracking links page with its clicks and
sign-ups, as "Ticket link · {type}".

Made the first time the editor's list shows a hidden type (one per type:
uq_tracking_links_ticket_type), and read for the page in one keyed read.
"""
from __future__ import annotations

from sqlalchemy import select, text

from app.api.links.models import TrackingLinks

KIND = "ticket_type"


def url(link: TrackingLinks) -> str:
    from app.api.guest_posters.links import short_url

    return short_url(link)


async def for_types(session, event, types: list, *, make: bool) -> dict[int, str]:
    """{type id: short link} for the hidden types of `types`; with `make`,
    the missing ones are made (flushed; the caller commits)."""
    from app.api.links import service as links

    hidden = [t for t in types if t.is_hidden]
    if not hidden:
        return {}
    found = {lid: row for lid, row in (await session.execute(
        select(TrackingLinks.ticket_type_id, TrackingLinks).where(
            TrackingLinks.ticket_type_id.in_([t.id for t in hidden]), TrackingLinks.is_deleted == False,  # noqa: E712
        )
    )).all()}
    if make:
        for t in hidden:
            if t.id in found:
                continue
            await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"ticket_short:{t.id}"})
            again = await session.scalar(select(TrackingLinks).where(
                TrackingLinks.ticket_type_id == t.id, TrackingLinks.is_deleted == False))  # noqa: E712
            if again is None:
                for _ in range(5):
                    code = links.new_code()
                    if await session.scalar(select(TrackingLinks.id).where(TrackingLinks.code == code)) is None:
                        again = TrackingLinks(club_id=event.club_id, event_id=event.id, ticket_type_id=t.id, kind=KIND,
                                              name=f"Ticket link · {t.name}"[:80], code=code,
                                              utm_source="ticket_link", utm_medium="share")
                        session.add(again)
                        await session.flush()
                        break
            if again is not None:
                found[t.id] = again
    return {tid: url(row) for tid, row in found.items()}
