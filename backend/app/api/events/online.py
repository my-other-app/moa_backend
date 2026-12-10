"""An online event's card (batch 17): which platform, and the join link for
its ticket holders.

- `online_platform` on the public event payloads: worked out from the
  joining link's host when the event is read (nothing stored): Google Meet,
  Zoom, Microsoft Teams or YouTube; null for any other host, no link, or an
  event that is not online. The link itself is never in a public payload.
- The join link: `GET /events/tickets/{ticket_id}/join`, for the ticket's
  signed-in holder or with the ticket's emailed link signature (`?s=`, the
  same one the ticket PDF link carries). The link is given from
  JOIN_OPENS_BEFORE before the start until the event's end; before that the
  answer says when it opens. GET /events/tickets/{ticket_id} carries the
  same state as `online_join` for the signed-in holder.

The joining link is `events.url` (the dashboard's "Joining link"; MCP's
`online_url`).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlsplit

#: The link is given from this long before the start.
JOIN_OPENS_BEFORE = timedelta(minutes=15)

#: Host (or its parent domain) -> the name the card shows.
PLATFORMS = (
    ("meet.google.com", "Google Meet"),
    ("zoom.us", "Zoom"),
    ("zoom.com", "Zoom"),
    ("teams.microsoft.com", "Microsoft Teams"),
    ("teams.live.com", "Microsoft Teams"),
    ("youtube.com", "YouTube"),
    ("youtu.be", "YouTube"),
)


def _host(url: Optional[str]) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        return (urlsplit(raw).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def platform_of(url: Optional[str]) -> Optional[str]:
    """"Google Meet", "Zoom", "Microsoft Teams", "YouTube", or None."""
    host = _host(url)
    if not host:
        return None
    for domain, name in PLATFORMS:
        if host == domain or host.endswith("." + domain):
            return name
    return None


def online_platform(event) -> Optional[str]:
    """For the public payloads: only for an online event."""
    if event is None or not getattr(event, "is_online", False):
        return None
    return platform_of(getattr(event, "url", None))


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    from app.core.utils.db_fields import IST

    return value.replace(tzinfo=IST) if value.tzinfo is None else value


def join_state(reg, event, now: Optional[datetime] = None) -> Optional[dict]:
    """What the ticket page's online card shows, or None for an event that is not online.

    {platform, opens_at, ends_at, status, join_url}; status is
    - "open": join_url is the link (from 15 minutes before the start to the end);
    - "not_yet": before that; opens_at says when;
    - "ended": after the end;
    - "no_link": the club has not set a link yet;
    - "unavailable": the ticket is revoked or removed, not paid for on a paid
      event, or the event was cancelled.
    join_url is null unless status is "open"."""
    if event is None or not getattr(event, "is_online", False):
        return None
    from app.api.closeout.models import EventStatus

    now = now or datetime.now(timezone.utc)
    starts = _aware(event.event_datetime)
    ends = starts + timedelta(hours=float(event.duration or 0)) if starts else None
    opens = starts - JOIN_OPENS_BEFORE if starts else None
    link = (getattr(event, "url", None) or "").strip()
    out = dict(platform=platform_of(link), opens_at=opens, ends_at=ends, status="open", join_url=None)
    unpaid = bool(event.has_fee) and not bool(getattr(reg, "is_paid", False))
    if (
        reg is None or getattr(reg, "is_deleted", False) or getattr(reg, "ticket_revoked_at", None) is not None or unpaid
        or getattr(event, "is_deleted", False) or getattr(event, "lifecycle", None) is EventStatus.cancelled
    ):
        out["status"] = "unavailable"
    elif not link:
        out["status"] = "no_link"
    elif opens is not None and now < opens:
        out["status"] = "not_yet"
    elif ends is not None and ends > starts and now >= ends:
        out["status"] = "ended"
    else:
        out["join_url"] = link
    return out
