"""Named teams in a club (O26, batch 6 E6): "Core team", "Design", "Outreach".

A label for people, kept apart from roles: a role says what someone may do,
a team only says who they work with. Each member is on one team at most
(club_members.team_id); the club's own account too (club_teams.has_owner).
Owners and admins manage them (club_access.policy._TEAMS); everyone at the
club reads the list. The list is keyset-paged by name (case ignored), id.
"""
from __future__ import annotations

from typing import Optional

from fastapi import status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.api.club_access.models import MAX_TEAMS, ClubMembers, ClubTeams
from app.api.discover import cursor as cursors
from app.response import CustomHTTPException

CURSOR = "club-teams"


def _refuse(code: int, message: str, error_code: str, **extra) -> CustomHTTPException:
    return CustomHTTPException(status_code=code, message=message, error_code=error_code, **extra)


def _name(raw: str) -> str:
    name = " ".join((raw or "").split())
    if not name:
        raise _refuse(422, "Give the team a name.", "TEAM_NAME_REQUIRED", errors={"name": "Required."})
    return name[:60]


async def _team(session, club_id: int, team_id: int) -> ClubTeams:
    team = await session.scalar(select(ClubTeams).where(ClubTeams.id == team_id, ClubTeams.club_id == club_id))
    if team is None:
        raise _refuse(status.HTTP_404_NOT_FOUND, "That team could not be found.", "TEAM_NOT_FOUND")
    return team


async def names(session, club_id: int) -> dict[int, str]:
    """{team id: name} for the club (at most MAX_TEAMS)."""
    rows = await session.execute(select(ClubTeams.id, ClubTeams.name).where(ClubTeams.club_id == club_id))
    return {i: n for i, n in rows.all()}


async def owner_team(session, club_id: int) -> Optional[ClubTeams]:
    return await session.scalar(select(ClubTeams).where(ClubTeams.club_id == club_id, ClubTeams.has_owner == True))  # noqa: E712


def out(team: ClubTeams, members: int = 0) -> dict:
    return {"id": team.id, "name": team.name, "members": members + (1 if team.has_owner else 0), "has_owner": bool(team.has_owner)}


async def page(session, club_id: int, *, q: Optional[str], limit: int, after: Optional[str]) -> dict:
    key = func.lower(ClubTeams.name)
    stmt = select(ClubTeams).where(ClubTeams.club_id == club_id)
    if q and q.strip():
        stmt = stmt.where(key.contains(q.strip().lower(), autoescape=True))
    values = cursors.decode(after, CURSOR, ["str", "int"])
    if values is not None:
        stmt = stmt.where(cursors.after([(key, False), (ClubTeams.id, False)], values))
    rows = list((await session.scalars(stmt.order_by(key, ClubTeams.id).limit(limit + 1))).all())
    more = len(rows) > limit
    rows = rows[:limit]
    counts = {}
    if rows:
        counts = dict((await session.execute(
            select(ClubMembers.team_id, func.count())
            .where(ClubMembers.team_id.in_([t.id for t in rows]), ClubMembers.status != "removed")
            .group_by(ClubMembers.team_id)
        )).all())
    last = rows[-1] if rows else None
    return {
        "items": [out(t, int(counts.get(t.id, 0))) for t in rows],
        "next": cursors.encode(CURSOR, [last.name.lower(), last.id]) if more and last else None,
    }


async def create(session, club_id: int, raw_name: str) -> ClubTeams:
    name = _name(raw_name)
    have = await session.scalar(select(func.count()).select_from(ClubTeams).where(ClubTeams.club_id == club_id))
    if (have or 0) >= MAX_TEAMS:
        raise _refuse(409, f"A club can name up to {MAX_TEAMS} teams.", "TEAM_LIMIT")
    await _name_free(session, club_id, name)
    team = ClubTeams(club_id=club_id, name=name)
    session.add(team)
    await _flush_named(session, team)
    return team


async def rename(session, club_id: int, team_id: int, raw_name: str) -> ClubTeams:
    team = await _team(session, club_id, team_id)
    name = _name(raw_name)
    await _name_free(session, club_id, name, but=team.id)
    team.name = name
    await _flush_named(session, team)
    return team


def _taken() -> CustomHTTPException:
    return _refuse(409, "There is a team with that name already.", "TEAM_NAME_TAKEN", errors={"name": "Taken."})


async def _name_free(session, club_id: int, name: str, but: Optional[int] = None) -> None:
    stmt = select(ClubTeams.id).where(ClubTeams.club_id == club_id, func.lower(ClubTeams.name) == name.lower())
    if but is not None:
        stmt = stmt.where(ClubTeams.id != but)
    if await session.scalar(stmt.limit(1)) is not None:
        raise _taken()


async def _flush_named(session, team: ClubTeams) -> None:
    """The unique index decides a race the check above lost."""
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError:
        if team in session:
            session.expunge(team)
        raise _taken()


async def delete(session, club_id: int, team_id: int) -> int:
    """Its people are left on no team (the foreign key's SET NULL, done here
    too so the session's own rows agree). The number of people it had."""
    team = await _team(session, club_id, team_id)
    moved = (await session.execute(
        update(ClubMembers).where(ClubMembers.team_id == team.id).values(team_id=None)
    )).rowcount or 0
    had = int(moved) + (1 if team.has_owner else 0)
    await session.delete(team)
    await session.flush()
    return had


async def assign(session, club_id: int, *, member_id: Optional[int], team_id: Optional[int]) -> dict:
    """Put one person on a team, or on none (team_id null). member_id null:
    the club's own account (the owner)."""
    team = await _team(session, club_id, team_id) if team_id is not None else None
    if member_id is None:
        current = await owner_team(session, club_id)
        if current is not None and (team is None or current.id != team.id):
            current.has_owner = False
            await session.flush()
        if team is not None:
            team.has_owner = True
        await session.flush()
        return {"member_id": None, "team": {"id": team.id, "name": team.name} if team else None}
    member = await session.scalar(select(ClubMembers).where(
        ClubMembers.id == member_id, ClubMembers.club_id == club_id, ClubMembers.status != "removed"))
    if member is None:
        raise _refuse(status.HTTP_404_NOT_FOUND, "That person isn't on the club's access list.", "MEMBER_NOT_FOUND")
    member.team_id = team.id if team else None
    await session.flush()
    return {"member_id": member.id, "team": {"id": team.id, "name": team.name} if team else None}
