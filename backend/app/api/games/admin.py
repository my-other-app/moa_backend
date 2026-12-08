"""The admin portal's games overview: GET /api/v1/admin/games/overview."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from app.api.clubs.models import Clubs
from app.api.events.models import Events
from app.api.games import common
from app.api.games.models import (
    GameCardScores,
    GameHuntClaims,
    GameHuntScores,
    GameMeetings,
    GamePlayers,
    GameSettings,
)
from app.api.subscriptions.models import ClubSubscriptions, PlanFeatures, Plans, SubscriptionStatus
from app.core.auth.dependencies import AdminAuth
from app.db.core import SessionDep

router = APIRouter(prefix="/admin/games", tags=["admin"])

CONNECTED_WITHIN = timedelta(minutes=5)


def _by_event(session, column, table, *where):
    return session.execute(select(table.event_id, func.count()).where(*where).group_by(table.event_id))


@router.get("/overview", summary="Where the games are on, and how they are played")
async def overview(
    session: SessionDep, user: AdminAuth, date_from: Optional[datetime] = Query(None, alias="from"), date_to: Optional[datetime] = Query(None, alias="to"),
    q: Optional[str] = Query(None, max_length=100, description="Words in the event's or its club's name (3+ letters each)"),
    limit: Optional[int] = Query(None, ge=1, le=100, description="A page of rows (batch 6); left out with no `after` or `q`, every row as before"),
    after: Optional[str] = Query(None, max_length=300, description="next_cursor of the page before"),
) -> dict:
    """GM1. `totals` always cover the whole range (and `q`), in SQL; `rows`
    are one keyset page, newest event first, when `limit`, `after` or `q` is
    given (batch 6, PARITY 11.1), else every row (older admin builds)."""
    from app.api.admin_console.search import _like, _words
    from app.api.discover import cursor as cursors
    from app.api.search import text as stext
    from app.response import CustomHTTPException

    now = common.now()
    conds = [Events.is_deleted == False, (GameSettings.cards_on == True) | (GameSettings.hunt_on == True)]  # noqa: E712
    if date_from is not None:
        conds.append(Events.event_datetime >= date_from)
    if date_to is not None:
        conds.append(Events.event_datetime <= date_to)
    words = _words(await stext.normalise(session, q)) if q and q.strip() else []
    if q and q.strip() and not words:
        raise CustomHTTPException(422, message="Search words need 3 letters or more.", error_code="QUERY_TOO_SHORT")
    # Each word in the event's text or its club's (batch 8): the club side is
    # a set of club ids found on ix_clubs_search_trgm, so no join is needed.
    conds += [
        Events.search_text.like(_like(w), escape="\\")
        | Events.club_id.in_(select(Clubs.id).where(Clubs.search_text.like(_like(w), escape="\\"), Clubs.is_deleted == False))  # noqa: E712
        for w in words
    ]
    paged = limit is not None or after is not None or bool(words)
    page_conds = list(conds)
    if after is not None:
        start = cursors.decode(after, "games-overview", ["dt", "int"])
        if start is None:
            raise CustomHTTPException(422, message="Invalid request", errors={"after": "This cursor is not one this list gave out."})
        page_conds.append(cursors.after([(Events.event_datetime, True), (Events.id, True)], start))
    size = limit or 50
    q_rows = (
        select(GameSettings, Events.name, Events.slug, Events.event_datetime, Events.club_id, Clubs.name)
        .join(Events, Events.id == GameSettings.event_id)
        .outerjoin(Clubs, Clubs.id == Events.club_id)
        .where(*page_conds)
        .order_by(Events.event_datetime.desc(), Events.id.desc())
    )
    if paged:
        q_rows = q_rows.limit(size + 1)
    base = (await session.execute(q_rows)).all()
    more = paged and len(base) > size
    base = base[:size] if paged else base
    ids = [r[0].event_id for r in base]

    async def per_event(table, *where):
        if not ids:
            return {}
        rows = await session.execute(select(table.event_id, func.count()).where(table.event_id.in_(ids), *where).group_by(table.event_id))
        return {e: int(n) for e, n in rows.all()}

    from app.api.games.models import GameReveals

    players = await per_event(GamePlayers)
    connected = await per_event(GamePlayers, GamePlayers.last_seen_at > now - CONNECTED_WITHIN)
    reveals = await per_event(GameReveals)
    collects = await per_event(GameMeetings, GameMeetings.scanned == True)  # noqa: E712
    claims = await per_event(GameHuntClaims)
    decks = await per_event(GameCardScores, GameCardScores.completed_at.isnot(None))
    hunts = await per_event(GameHuntScores, GameHuntScores.completed_at.isnot(None))
    rows = []
    for s, name, slug, at, club_id, club_name in base:
        e = s.event_id
        rows.append(
            {
                "event_id": e,
                "event": name,
                "event_name": name,
                "club_name": club_name,
                "slug": slug,
                "event_datetime": at,
                "club_id": club_id,
                "club": club_name,
                "cards_on": s.cards_on,
                "hunt_on": s.hunt_on,
                "players": players.get(e, 0),
                "connected_now": connected.get(e, 0),
                "reveals": reveals.get(e, 0),
                "collects": collects.get(e, 0),
                "hunt_claims": claims.get(e, 0),
                "decks_completed": decks.get(e, 0),
                "hunts_completed": hunts.get(e, 0),
            }
        )

    # The whole range's figures, whatever the page: one count per table over
    # the range's events (a subquery), never every row in Python.
    in_range = select(GameSettings.event_id).join(Events, Events.id == GameSettings.event_id).where(*conds)

    async def total(table, *where, only=None):
        stmt = select(func.count()).select_from(table).where(table.event_id.in_(in_range), *where)
        if only is not None:
            stmt = stmt.join(GameSettings, GameSettings.event_id == table.event_id).where(only == True)  # noqa: E712
        return int(await session.scalar(stmt) or 0)

    events_n, cards_n, hunt_n = (await session.execute(
        select(func.count(), func.count().filter(GameSettings.cards_on == True), func.count().filter(GameSettings.hunt_on == True))  # noqa: E712
        .select_from(GameSettings).join(Events, Events.id == GameSettings.event_id).where(*conds)
    )).one()
    totals = {
        "cards": {"events": int(cards_n), "players": await total(GamePlayers, only=GameSettings.cards_on), "reveals": await total(GameReveals),
                  "collects": await total(GameMeetings, GameMeetings.scanned == True),  # noqa: E712
                  "decks_completed": await total(GameCardScores, GameCardScores.completed_at.isnot(None))},
        "hunt": {"events": int(hunt_n), "players": await total(GamePlayers, only=GameSettings.hunt_on), "claims": await total(GameHuntClaims),
                 "hunts_completed": await total(GameHuntScores, GameHuntScores.completed_at.isnot(None))},
        "events": int(events_n),
        "players": await total(GamePlayers),
        "connected_now": await total(GamePlayers, GamePlayers.last_seen_at > now - CONNECTED_WITHIN),
    }
    last = base[-1] if base else None
    next_cursor = cursors.encode("games-overview", [last[3], last[0].event_id]) if more and last else None
    # Clubs with each feature, per plan: the plans a platform admin ticked them on.
    plan_rows = (
        await session.execute(
            select(Plans.key, Plans.name, PlanFeatures.game_cards, PlanFeatures.game_hunt, func.count(func.distinct(ClubSubscriptions.club_id)))
            .join(PlanFeatures, PlanFeatures.plan_id == Plans.id)
            .outerjoin(
                ClubSubscriptions,
                (ClubSubscriptions.plan_id == Plans.id)
                & (ClubSubscriptions.is_deleted == False)  # noqa: E712
                & (ClubSubscriptions.status.in_([SubscriptionStatus.active, SubscriptionStatus.trial])),
            )
            .where(Plans.is_deleted == False)  # noqa: E712
            .group_by(Plans.key, Plans.name, Plans.sort_order, PlanFeatures.game_cards, PlanFeatures.game_hunt)
            .order_by(Plans.sort_order)
        )
    ).all()
    plans = [{"plan": k, "name": n, "game_cards": bool(c), "game_hunt": bool(h), "clubs": int(clubs)} for k, n, c, h, clubs in plan_rows]
    return {
        "from": date_from,
        "to": date_to,
        "totals": totals,
        "rows": rows,
        "q": q,
        "limit": size if paged else None,
        "next_cursor": next_cursor,
        "plans": plans,
        "clubs_with": {
            "game_cards": sum(p["clubs"] for p in plans if p["game_cards"]),
            "game_hunt": sum(p["clubs"] for p in plans if p["game_hunt"]),
        },
    }
