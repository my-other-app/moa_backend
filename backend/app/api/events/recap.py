"""A past event's recap for one of its guests (batch 8, D9; the app's E12
"Past event -- you attended"): when they were checked in, their team, how
many showed up, and the winners. On /events/info as `recap`, once the event
is over, for the caller's own registration only.

- show_ups: the event's check-ins (one count over check_ins by event).
- winners: the competition's placings (1-3, per track), by team name only;
  no person is named (the guest's own place stays `user_position`).
- projects (batch 9): the competition's submissions that are complete
  (competition_submissions.completed_at: everything required is in), one per
  team; 0 for an event with no competition.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select


def is_over(event) -> bool:
    start = event.event_datetime
    if start is None:
        return False
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return start + timedelta(hours=float(event.duration or 0)) <= datetime.now(timezone.utc)


def _iso(at):
    if at is None:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).isoformat()


async def recap(session, event, registration) -> dict:
    from app.api.checkins.models import CheckIns
    from app.api.club_ops.models import CompetitionPlacings
    from app.api.competitions.models import (
        CompetitionSubmissions,
        CompetitionTeamMembers,
        CompetitionTeams,
        CompetitionTracks,
        Competitions,
    )

    team = (await session.execute(
        select(CompetitionTeams.id, CompetitionTeams.name)
        .join(CompetitionTeamMembers, CompetitionTeamMembers.team_id == CompetitionTeams.id)
        .where(CompetitionTeamMembers.registration_id == registration.id).limit(1)
    )).first()
    show_ups = int(await session.scalar(select(func.count()).select_from(CheckIns).where(CheckIns.event_id == event.id)) or 0)
    projects = int(await session.scalar(
        select(func.count()).select_from(CompetitionSubmissions)
        .join(CompetitionTeams, CompetitionTeams.id == CompetitionSubmissions.team_id)
        .join(Competitions, Competitions.id == CompetitionTeams.competition_id)
        .where(Competitions.event_id == event.id, CompetitionSubmissions.completed_at.isnot(None))
    ) or 0)
    winners = [
        {"position": int(pos), "team": {"id": tid, "name": tname}, "track": {"id": trid, "name": trname} if trid else None,
         "yours": bool(team and team.id == tid)}
        for pos, tid, tname, trid, trname in (await session.execute(
            select(CompetitionPlacings.position, CompetitionTeams.id, CompetitionTeams.name, CompetitionTracks.id, CompetitionTracks.name)
            .join(Competitions, Competitions.id == CompetitionPlacings.competition_id)
            .join(CompetitionTeams, CompetitionTeams.id == CompetitionPlacings.team_id)
            .outerjoin(CompetitionTracks, CompetitionTracks.id == CompetitionPlacings.track_id)
            .where(Competitions.event_id == event.id)
            .order_by(CompetitionTracks.sort_order.nulls_first(), CompetitionPlacings.position)
        )).all()
    ]
    return {
        "attended": bool(registration.is_attended),
        "checked_in_at": _iso(registration.attended_on),
        "team": {"id": team.id, "name": team.name} if team else None,
        "show_ups": show_ups,
        "projects": projects,
        "winners": winners,
        "position": registration.position,
    }
