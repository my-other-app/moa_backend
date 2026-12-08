"""Club moderation and discovery controls for admins (batch 3).

Club states (clubs.moderation_state):
- ok;
- warned: a note the club sees on its dashboard (GET /clubs/moderation);
  the club works as before;
- blocked: the club is not listed (moa_club_listed: its page, its posts and
  its events leave every public list, search and the site) and makes no new
  events (gates.check_event_create: 403 CLUB_BLOCKED). Existing tickets and
  guests are untouched. Reversible with "clear".
Pushes: a club's pushes (posts to followers, live-room and event updates)
are held until `pushes_paused_until`; the post or update itself stands.
Events: `hidden_from_discovery` keeps an event off discover, the app's
lists and search without deleting it; its page and tickets still work.

Every change is audited; WHO: MODERATE (Owner, Content, Support).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select

from app.api.audit import service as audit
from app.response import CustomHTTPException

STATES = ("ok", "warned", "blocked")
MAX_PAUSE_HOURS = 24 * 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(v):
    return v.isoformat() if v else None


def pushes_paused(club, now: Optional[datetime] = None) -> bool:
    until = getattr(club, "pushes_paused_until", None)
    return bool(until and until > (now or _now()))


async def club_pushes_paused(session, club_id: Optional[int]) -> bool:
    """For senders that hold only the id: one primary-key read."""
    from app.api.clubs.models import Clubs

    if not club_id:
        return False
    until = await session.scalar(select(Clubs.pushes_paused_until).where(Clubs.id == club_id))
    return bool(until and until > _now())


def state_out(club) -> dict:
    return {
        "club_id": club.id, "state": club.moderation_state or "ok", "note": club.moderation_note,
        "at": _iso(club.moderation_at), "pushes_paused_until": _iso(club.pushes_paused_until) if pushes_paused(club) else None,
        "pushes_note": club.pushes_note if pushes_paused(club) else None,
        # The public "Verified" tag (batch 5): set_verified.
        "verified_badge": bool(getattr(club, "verified_badge", False)),
        "verified_badge_at": _iso(getattr(club, "verified_badge_at", None)),
    }


async def _club(session, club_id: int):
    from app.api.clubs.models import Clubs

    club = await session.scalar(select(Clubs).where(Clubs.id == club_id, Clubs.is_deleted == False).with_for_update())  # noqa: E712
    if club is None:
        raise CustomHTTPException(404, message="Club not found", error_code="CLUB_NOT_FOUND")
    return club


async def set_state(session, admin, club_id: int, state: str, note: Optional[str], request=None) -> dict:
    if state not in STATES:
        raise CustomHTTPException(422, message="state is ok, warned or blocked.", error_code="INVALID_STATE")
    note = " ".join((note or "").split())[:500] or None
    if state != "ok" and not note:
        raise CustomHTTPException(422, message="Say why: the club sees this note.", error_code="NOTE_REQUIRED")
    club = await _club(session, club_id)
    before = club.moderation_state or "ok"
    club.moderation_state, club.moderation_note, club.moderation_at = state, (note if state != "ok" else None), _now()
    verb = {"ok": "Cleared", "warned": "Warned", "blocked": "Blocked"}[state]
    await audit.record(session, actor=admin, action={"ok": "club.clear", "warned": "club.warn", "blocked": "club.block"}[state],
                       entity_type="club", entity_id=club.id, summary=f"{verb} club {club.name}"[:255],
                       details={"from": before, "to": state, "note": note}, request=request)
    await session.commit()
    await session.refresh(club)
    return {**state_out(club), "listed": bool(club.listed)}


async def pause_pushes(session, admin, club_id: int, hours: int, note: Optional[str], request=None) -> dict:
    if not 1 <= hours <= MAX_PAUSE_HOURS:
        raise CustomHTTPException(422, message=f"hours is 1 to {MAX_PAUSE_HOURS}.", error_code="INVALID_HOURS")
    club = await _club(session, club_id)
    club.pushes_paused_until = _now() + timedelta(hours=hours)
    club.pushes_note = " ".join((note or "").split())[:300] or None
    await audit.record(session, actor=admin, action="club.pushes_pause", entity_type="club", entity_id=club.id,
                       summary=f"Paused {club.name}'s pushes for {hours} h"[:255],
                       details={"hours": hours, "until": club.pushes_paused_until.isoformat(), "note": club.pushes_note}, request=request)
    await session.commit()
    return state_out(club)


async def resume_pushes(session, admin, club_id: int, request=None) -> dict:
    club = await _club(session, club_id)
    was = club.pushes_paused_until
    club.pushes_paused_until, club.pushes_note = None, None
    await audit.record(session, actor=admin, action="club.pushes_resume", entity_type="club", entity_id=club.id,
                       summary=f"Let {club.name}'s pushes go again"[:255], details={"was_until": _iso(was)}, request=request)
    await session.commit()
    return state_out(club)


async def set_event_hidden(session, admin, event_id: int, hidden: bool, note: Optional[str], request=None) -> dict:
    from app.api.events.models import Events
    from app.api.search.outbox import SearchOutbox

    event = await session.scalar(select(Events).where(Events.id == event_id, Events.is_deleted == False).with_for_update())  # noqa: E712
    if event is None:
        raise CustomHTTPException(404, message="Event not found", error_code="EVENT_NOT_FOUND")
    if bool(event.hidden_from_discovery) != hidden:
        event.hidden_from_discovery = hidden
        # Search reads `listed` off the event's document: send it again.
        session.add(SearchOutbox(kind="event", ref_id=event.id))
        await audit.record(session, actor=admin, action="event.discovery_hide" if hidden else "event.discovery_show",
                           entity_type="event", entity_id=event.id,
                           summary=f"{'Hid' if hidden else 'Showed'} {event.name} {'from' if hidden else 'in'} discovery"[:255],
                           details={"note": " ".join((note or "").split())[:300] or None}, request=request)
    await session.commit()
    return {"event_id": event.id, "hidden_from_discovery": bool(event.hidden_from_discovery)}


def ensure_not_blocked(club) -> None:
    if club is not None and (getattr(club, "moderation_state", None) or "ok") == "blocked":
        raise CustomHTTPException(403, message="This club is blocked by the platform, so it can't make new events. "
                                  "Write to support to talk about it.", error_code="CLUB_BLOCKED")


async def set_verified(session, admin, club_id: int, verified: bool, note: Optional[str] = None, request=None) -> dict:
    """Give or take back the public "Verified" tag (batch 5, item 2).
    Idempotent: setting what is already set changes nothing and records nothing."""
    club = await _club(session, club_id)
    note = " ".join((note or "").split())[:300] or None
    if bool(club.verified_badge) != bool(verified):
        club.verified_badge = bool(verified)
        club.verified_badge_at = _now() if verified else None
        club.verified_badge_by = admin.id if verified else None
        await audit.record(session, actor=admin, action="club.verified_badge" if verified else "club.verified_badge_removed",
                           entity_type="club", entity_id=club.id,
                           summary=f"{'Verified' if verified else 'Took the Verified tag from'} club {club.name}"[:255],
                           details={"verified": bool(verified), "note": note}, request=request)
        # The public lists keep their answers for about a minute (discover.cache): the tag shows after that.
    await session.commit()
    await session.refresh(club)
    return state_out(club)
