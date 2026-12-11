"""The signed-in reader's own lines on a public event page (batch 5, items 3
and 6): "N from your college" and whether they follow the club.

Kept apart from GET /discover/events/{ref}, which is the same for everyone
(the site keeps it for a few minutes, ISR): the site asks this after the
page has drawn, only when someone is signed in. Signed out, every field is
null and nothing is read.

"From your college": the confirmed (not removed, not revoked) registrations
of the event whose account's profile names the reader's organisation
(user_profiles.org_id), the reader left out. One count, through
uq_registrations_event_user_live (the event's live registrations) and
ix_user_profiles_org_user (the organisation's people), kept for five
minutes per (event, organisation) in the shared cache: a popular event's
page read by a thousand people of one college counts once.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import and_, func, select

from app.api.clubs.models import ClubUsersLink
from app.api.discover import cache
from app.api.events.models import EventRegistrationsLink
from app.api.orgs.models import Organizations
from app.api.users.models import UserProfiles
from app.response import CustomHTTPException

COUNT_TTL = 300.0


def nobody() -> dict:
    return {"signed_in": False, "from_your_college": None, "following_club": None, "certificate_url": None}


async def _org_of(session, user_id: int) -> Optional[tuple[int, str]]:
    row = (await session.execute(
        select(Organizations.id, Organizations.name)
        .join(UserProfiles, UserProfiles.org_id == Organizations.id)
        .where(UserProfiles.user_id == user_id, UserProfiles.is_deleted == False)  # noqa: E712
        .order_by(UserProfiles.id.desc()).limit(1)
    )).first()
    return (row[0], row[1]) if row else None


async def college_count(session, event_id: int, org_id: int) -> int:
    """Every confirmed registration of the event from the organisation (the reader included; the caller takes them off)."""
    async def build(s, _now) -> int:
        return int(await s.scalar(
            select(func.count())
            .select_from(EventRegistrationsLink)
            .join(UserProfiles, and_(
                UserProfiles.user_id == EventRegistrationsLink.user_id,
                UserProfiles.org_id == org_id, UserProfiles.is_deleted == False,  # noqa: E712
            ))
            .where(
                EventRegistrationsLink.event_id == event_id, EventRegistrationsLink.is_deleted == False,  # noqa: E712
                EventRegistrationsLink.ticket_revoked_at.is_(None),
            )
        ) or 0)

    return await cache.kept(cache.shared, ("college-count", event_id, org_id), build, session, datetime.now(timezone.utc), ttl=COUNT_TTL)


async def for_event(session, ref: str, user) -> dict:
    """404 for an event the public cannot open (as the page)."""
    from app.api.discover import service

    found = await service.public_event_ids(session, ref)
    if found is None:
        raise CustomHTTPException(404, message="Event not found")
    if user is None:
        return nobody()
    event_id, club_id = found
    out = {"signed_in": True, "from_your_college": None, "following_club": False, "certificate_url": None}
    # Batch 25: the reader's own certificate, once issued and not revoked (ix_registrations_user_certificates).
    from app.api.events.certificates import public_url_of

    issued = await session.scalar(select(EventRegistrationsLink).where(
        EventRegistrationsLink.event_id == event_id, EventRegistrationsLink.user_id == user.id,
        EventRegistrationsLink.is_deleted == False,  # noqa: E712
        EventRegistrationsLink.certificate_issued_at.isnot(None), EventRegistrationsLink.certificate_revoked_at.is_(None),
    ).limit(1))
    if issued is not None:
        out["certificate_url"] = public_url_of(issued)
    org = await _org_of(session, user.id)
    if org is not None:
        n = await college_count(session, event_id, org[0])
        mine = await session.scalar(select(func.count()).select_from(EventRegistrationsLink).where(
            EventRegistrationsLink.event_id == event_id, EventRegistrationsLink.user_id == user.id,
            EventRegistrationsLink.is_deleted == False, EventRegistrationsLink.ticket_revoked_at.is_(None),  # noqa: E712
        ))
        # The cached count may be a few minutes old: never below nothing.
        out["from_your_college"] = {"count": max(0, n - int(mine or 0)), "org_id": org[0], "org_name": org[1]}
    if club_id is not None:
        out["following_club"] = bool(await session.scalar(select(ClubUsersLink.id).where(
            ClubUsersLink.club_id == club_id, ClubUsersLink.user_id == user.id,
            ClubUsersLink.is_following == True, ClubUsersLink.is_deleted == False,  # noqa: E712
        ).limit(1)))
    return out

