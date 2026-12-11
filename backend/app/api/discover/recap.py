"""The past-event page's recap (batch 25, W10.07): what the public may see of
an event once it has ended. Null before then, and for a cancelled event.

Only public-safe data: counts, the rating's mean, the winners the club
marked (first name and last initial, with their team), and the pictures
the club itself posted publicly on its page around the event.

    attended_count  checked-in registrations (not removed)
    demos_count     teams whose submission is complete, on an event with a
                    competition switched on; null when it has none
    rating_avg      the mean star rating to one place; null with no ratings
    rating_count    how many rated
    winners         [{place, name, team}] by place, at most WINNERS_MAX
    photos          [url]: images of the club's own posts from the start of
                    the event to PHOTOS_AFTER past its end, at most PHOTOS_MAX

Five small reads on indexed columns, kept RECAP_SECONDS per event (an
ended event changes rarely, and the page itself is cached by the site).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select, text

RECAP_SECONDS = 300.0
WINNERS_MAX = 10
PHOTOS_MAX = 12
PHOTOS_AFTER = timedelta(days=14)


def public_name(full_name: Optional[str]) -> str:
    """"Ananya Raghavan" -> "Ananya R."; one word stays as it is."""
    parts = (full_name or "").split()
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]} {parts[-1][0].upper()}."


async def _build(session, event, starts: datetime, ends: datetime) -> dict:
    from app.api.competitions.models import CompetitionSubmissions, CompetitionTeamMembers, CompetitionTeams, Competitions
    from app.api.discover.service import _img
    from app.api.events.models import EventRatingsLink, EventRegistrationsLink as R
    from app.api.threads.models import ClubThreads

    attended = int(await session.scalar(
        select(func.count()).select_from(R).where(R.event_id == event.id, R.is_deleted == False, R.is_attended == True)  # noqa: E712
    ) or 0)
    avg, rated = (await session.execute(
        select(func.avg(EventRatingsLink.rating), func.count(EventRatingsLink.id)).where(
            EventRatingsLink.event_id == event.id, EventRatingsLink.is_deleted == False,  # noqa: E712
        )
    )).one()
    comp = await session.scalar(select(Competitions.id).where(Competitions.event_id == event.id, Competitions.enabled == True))  # noqa: E712
    demos = None
    if comp is not None:
        demos = int(await session.scalar(
            select(func.count()).select_from(CompetitionSubmissions)
            .join(CompetitionTeams, CompetitionTeams.id == CompetitionSubmissions.team_id)
            .where(CompetitionTeams.competition_id == comp, CompetitionSubmissions.completed_at.isnot(None))
        ) or 0)
    team_of = (
        select(CompetitionTeams.name)
        .join(CompetitionTeamMembers, CompetitionTeamMembers.team_id == CompetitionTeams.id)
        .where(CompetitionTeamMembers.registration_id == R.id)
        .limit(1).correlate(R).scalar_subquery()
    ) if comp is not None else None
    cols = [R.position, R.full_name] + ([team_of] if team_of is not None else [])
    won = (await session.execute(
        select(*cols).where(
            R.event_id == event.id, R.is_deleted == False, R.is_won == True,  # noqa: E712
            R.position.isnot(None), R.ticket_revoked_at.is_(None),
        ).order_by(R.position, R.id).limit(WINNERS_MAX)
    )).all()
    winners = [
        {"place": int(row[0]), "name": public_name(row[1]), "team": (row[2] if len(row) > 2 else None) or None}
        for row in won
    ]
    # The image column's type carries unhashable options: compare it in SQL text, read it through the entity.
    posts = (await session.scalars(
        select(ClubThreads).where(
            ClubThreads.club_id == event.club_id, ClubThreads.is_deleted == False,  # noqa: E712
            ClubThreads.held_at.is_(None), text("club_threads.image IS NOT NULL"),
            ClubThreads.created_at >= starts, ClubThreads.created_at <= ends + PHOTOS_AFTER,
        ).order_by(ClubThreads.created_at, ClubThreads.id).limit(PHOTOS_MAX)
    )).all()
    photos = [u for u in (_img(p.image, "large", "medium", "original") for p in posts) if u]
    return {
        "attended_count": attended,
        "demos_count": demos,
        "rating_avg": round(float(avg), 1) if avg is not None and rated else None,
        "rating_count": int(rated or 0),
        "winners": winners,
        "photos": photos,
    }


async def recap_of(session, event, now: datetime) -> Optional[dict]:
    """The recap once the event has ended; None before, and for a cancelled event."""
    from app.api import hot_reads
    from app.api.closeout.models import EventStatus
    from app.api.discover.service import _aware, _ends_at

    if event.lifecycle is EventStatus.cancelled:
        return None
    ends = _ends_at(event)
    if ends > now:
        return None
    starts = _aware(event.event_datetime)

    async def build():
        return await _build(session, event, starts, ends)

    return await hot_reads.kept(("event-recap", event.id), RECAP_SECONDS, build)
