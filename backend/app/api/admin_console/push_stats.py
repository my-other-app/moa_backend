"""Opens and turn-offs of an admin's push to everyone (batch 4 B, D30).

- Opened: the app says so when the push is tapped (POST
  /notifications/push-opened with the push's `push_id` from its data).
- Turned off: the person switched platform pushes off within a day of the
  push (PATCH /notifications/settings); the newest admin push of that day
  takes it.

Each person counts once per push: their notification_broadcast_states row
gets opened_at / turned_off_at, and only the write that set it adds one to
the push's counters. The counters are SHARDS rows per push (push_stats,
user id mod SHARDS), summed when read: no hot row. Only admin pushes
(type platform, from an admin) are counted, so club and topic pushes write
nothing here.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.notifications.models import NotificationBroadcasts as B
from app.api.notifications.models import NotificationBroadcastStates as S
from app.api.notifications.models import PushStats

KIND = "platform"
SHARDS = 16
TURN_OFF_WINDOW = timedelta(days=1)


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _first(session, user_id: int, broadcast_id, column: str) -> bool:
    """Set the person's `column` on this push once; True the first time."""
    now = _now()
    table = S.__table__
    stmt = pg_insert(table).values(user_id=user_id, broadcast_id=broadcast_id, **{column: now})
    stmt = stmt.on_conflict_do_update(
        index_elements=[table.c.user_id, table.c.broadcast_id], set_={column: now},
        where=table.c[column].is_(None),
    ).returning(table.c.user_id)
    return (await session.scalar(stmt)) is not None


async def _bump(session, broadcast_id, user_id: int, column: str) -> None:
    table = PushStats.__table__
    stmt = pg_insert(table).values(broadcast_id=broadcast_id, shard=user_id % SHARDS, **{column: 1})
    await session.execute(stmt.on_conflict_do_update(
        index_elements=[table.c.broadcast_id, table.c.shard], set_={column: table.c[column] + 1}))


async def opened(session, user_id: int, push_id: str) -> bool:
    """The caller commits. False: not an admin push, or already counted."""
    bid = await session.scalar(select(B.id).where(B.push_id == push_id, B.type == KIND, B.from_user_id.isnot(None)))
    if bid is None or not await _first(session, user_id, bid, "opened_at"):
        return False
    await _bump(session, bid, user_id, "opened")
    return True


async def turned_off(session, user_id: int) -> bool:
    """Platform pushes switched off: put it on the newest admin push of the
    last day, if any. The caller commits."""
    bid = await session.scalar(select(B.id).where(
        B.type == KIND, B.created_at >= _now() - TURN_OFF_WINDOW, B.from_user_id.isnot(None),
    ).order_by(B.created_at.desc()).limit(1))
    if bid is None or not await _first(session, user_id, bid, "turned_off_at"):
        return False
    await _bump(session, bid, user_id, "turned_off")
    return True


async def figures(session, broadcast_ids: list) -> dict:
    """{broadcast id: (opened, turned_off)} for a page of pushes."""
    if not broadcast_ids:
        return {}
    rows = (await session.execute(
        select(PushStats.broadcast_id, func.sum(PushStats.opened), func.sum(PushStats.turned_off))
        .where(PushStats.broadcast_id.in_(broadcast_ids)).group_by(PushStats.broadcast_id)
    )).all()
    return {r[0]: (int(r[1] or 0), int(r[2] or 0)) for r in rows}


def opened_pct(opened_count: int, reach) -> float | None:
    return round(100.0 * opened_count / reach, 1) if reach else None


async def keep_reach(session, push_id: str, reach: int | None) -> None:
    await session.execute(sa.update(B).where(B.push_id == push_id).values(reach=reach))
