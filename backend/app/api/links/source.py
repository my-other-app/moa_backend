"""Where a guest came from, as one line for the guest and Review lists (E3).

In order: the club's tracking link the page carried ("Instagram bio ·
instagram / social"), else the UTM tags the page's address had
("newsletter / email · dec-drop"), else a walk-up made at the door
("Walk-up at the door"); None when nothing is known. One query for the
page's tracking links, by primary key.
"""
from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import select

from app.api.links.models import TrackingLinks

WALKUP_DOMAIN = "walkup.myotherapp.in"


def _tags(source: Optional[str], medium: Optional[str], campaign: Optional[str] = None) -> str:
    head = " / ".join(x for x in (source, medium) if x)
    return " · ".join(x for x in (head, campaign) if x)


def from_utm(utm: Optional[dict]) -> Optional[str]:
    if not isinstance(utm, dict):
        return None
    return _tags(utm.get("source"), utm.get("medium"), utm.get("campaign")) or None


async def lines(session, rows: Iterable) -> dict:
    """{row.id: line or None} for rows with tracking_link_id, utm and email."""
    rows = list(rows)
    ids = {r.tracking_link_id for r in rows if getattr(r, "tracking_link_id", None)}
    named = {}
    if ids:
        for link in (await session.execute(
            select(TrackingLinks.id, TrackingLinks.name, TrackingLinks.utm_source, TrackingLinks.utm_medium)
            .where(TrackingLinks.id.in_(ids))
        )).all():
            tags = _tags(link.utm_source, link.utm_medium)
            named[link.id] = " · ".join(x for x in (link.name, tags) if x)
    out = {}
    for r in rows:
        line = named.get(getattr(r, "tracking_link_id", None)) or from_utm(getattr(r, "utm", None))
        if not line and (getattr(r, "walk_up", False) or (getattr(r, "email", None) or "").endswith("@" + WALKUP_DOMAIN)):
            line = "Walk-up at the door"
        out[r.id] = line or None
    return out
