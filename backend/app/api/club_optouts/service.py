"""Unsubscribing from a club's marketing emails (batch 18; batch 19 fix, owner decision 11 Dec).

Which emails: who an email goes to decides it, not what kind of message it is.
- To an event's registrants or guests (or its review queue): logistics
  ("Room changed to B2"), always delivered, no link, no opt-out check. That
  covers every event message: a typed announcement (BROADCAST), a designed
  CUSTOM email, the ticket, the journey emails (the day before, the reminder,
  the online reminder, the thank-you), the registration review emails,
  receipts and test sends.
- To a club's followers (people who follow the club and are not registrants
  of the event): marketing. Today that is the daily follower digest
  (app/api/clubs/digest.py). It carries the club's link and is held to the
  opt-outs. A follower send added later calls `is_marketing(audience=FOLLOWERS)`.

Such an email carries:
- a footer line with the link (the page asks first, so a link scanner
  opening it changes nothing);
- `List-Unsubscribe: <the same link>` and `List-Unsubscribe-Post:
  List-Unsubscribe=One-Click` (RFC 8058): the mail app's own button POSTs to
  it and that unsubscribes at once.

The link is signed (app.core.mail.links) over the club, the address's hash,
the event and the message, so it can't be pointed at another person or club.
The address itself is never in the link or the table: only its hash.

Respected at every later marketing send: the sender checks the person's row
(one read on uq_club_email_optouts_person) before writing, and the club is
left out ("unsubscribed from this club's updates").
"""
from __future__ import annotations

import hashlib
from typing import Optional
from urllib.parse import urlencode

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.club_optouts.models import ClubEmailOptOuts
from app.config import settings
from app.core.mail import links

#: Who a club email goes to (see the module's notes).
REGISTRANTS = "registrants"
FOLLOWERS = "followers"
#: Audiences whose emails are marketing.
MARKETING_AUDIENCES = frozenset({FOLLOWERS})
#: Messages.kind values that are marketing whatever the audience: none. Batch
#: 18 had BROADCAST here; an announcement to registrants is logistics (batch 19).
MARKETING_MESSAGE_KINDS: frozenset = frozenset()
#: Why a delivery was skipped.
SKIP_REASON = "unsubscribed from this club's updates"
SOURCES = ("link", "one_click")


def is_marketing(message_kind=None, *, audience: str = REGISTRANTS) -> bool:
    """Whether an email to this audience (and of this Messages.kind, when it
    is one) carries the link and is held to the opt-outs."""
    return audience in MARKETING_AUDIENCES or getattr(message_kind, "value", message_kind) in MARKETING_MESSAGE_KINDS


def email_hash(address: Optional[str]) -> str:
    """The person, as stored: SHA-256 of the address, trimmed and lower-cased."""
    from app.core.mail.suppression import normal

    return hashlib.sha256(f"moa-optout:{normal(address)}".encode()).hexdigest()


def _message(club_id: int, h: str, event_id: Optional[int], message_id) -> str:
    return f"club-optout:{int(club_id)}:{h}:{event_id or ''}:{message_id or ''}"


def token_ok(club_id: int, h: str, event_id: Optional[int], message_id, token: str) -> bool:
    return links.verify(_message(club_id, h, event_id, message_id), token or "")


def url(club_id: int, address: str, *, event_id: Optional[int] = None, message_id=None) -> str:
    """The person's own link, for the footer and the List-Unsubscribe header."""
    h = email_hash(address)
    query = {"c": int(club_id), "h": h}
    if event_id:
        query["e"] = int(event_id)
    if message_id:
        query["m"] = str(message_id)
    query["t"] = links.sign(_message(club_id, h, event_id, message_id))
    return f"{settings.PUBLIC_API_URL.rstrip('/')}/api/v1/unsubscribe/club?{urlencode(query)}"


def headers(link: str) -> dict:
    """RFC 2369 + RFC 8058: the mail app's one-click unsubscribe."""
    return {"List-Unsubscribe": f"<{link}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


async def opted_out(session, club_id: Optional[int], address: Optional[str]) -> bool:
    if club_id is None or not address:
        return False
    return bool(await session.scalar(
        select(ClubEmailOptOuts.id).where(ClubEmailOptOuts.club_id == club_id, ClubEmailOptOuts.email_hash == email_hash(address)).limit(1)
    ))


async def unsubscribe(session, club_id: int, h: str, *, event_id: Optional[int] = None, message_id=None, source: str = "link") -> bool:
    """Record it; a second time keeps the first row. True when a row was written."""
    import uuid

    mid = None
    if message_id:
        try:
            mid = uuid.UUID(str(message_id))
        except ValueError:
            mid = None
    res = await session.execute(
        pg_insert(ClubEmailOptOuts.__table__)
        .values(club_id=int(club_id), email_hash=h, event_id=event_id or None, message_id=mid,
                source=source if source in SOURCES else "link", created_at=func.now())
        .on_conflict_do_nothing(index_elements=["club_id", "email_hash"])
    )
    await session.commit()
    return bool(res.rowcount)


async def resubscribe(session, club_id: int, h: str) -> None:
    """The page's Undo: the row goes, and the club's updates come again."""
    await session.execute(delete(ClubEmailOptOuts).where(ClubEmailOptOuts.club_id == int(club_id), ClubEmailOptOuts.email_hash == h))
    await session.commit()


async def count_for_event(session, event_id: int, since) -> int:
    """Unsubscribes from this event's emails since `since` (ix_club_email_optouts_event)."""
    return int(await session.scalar(
        select(func.count()).select_from(ClubEmailOptOuts).where(ClubEmailOptOuts.event_id == event_id, ClubEmailOptOuts.created_at >= since)
    ) or 0)
