"""Each admin's own bell (G4, D6, NT1/NT2): their read state and the kinds
they muted, over the shared alert rows (admin_notifications).

Read for an admin = at or below their watermark (`read_through_id`), or a row
in admin_alert_reads. Only the last WINDOW_DAYS can be unread at all, so a
new admin does not start with the platform's whole history unread, and the
unread count is a range over ix_admin_notifications_created plus an
anti-join on the reads' primary key: bounded by a month of alerts, never the
table. "Mark all read" moves the watermark to the newest alert and drops
that admin's reads below it, so their reads stay a handful of rows.

The list pages by keyset (`before` = the last id seen, newest first); no
OFFSET.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import and_, delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import joinedload

from app.api.admin_alerts import service as alerts
from app.api.admin_alerts.models import AdminAlertReads, AdminAlertState, AdminNotifications
from app.response import CustomHTTPException

WINDOW_DAYS = 30
A = AdminNotifications
R = AdminAlertReads


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _state(session, admin_id: int) -> tuple[int, list[str]]:
    row = (await session.execute(
        select(AdminAlertState.read_through_id, AdminAlertState.muted_kinds).where(AdminAlertState.admin_id == admin_id)
    )).first()
    return (int(row[0]), list(row[1] or [])) if row else (0, [])


def _read_expr(admin_id: int, through: int):
    return sa.or_(A.id <= through, exists().where(R.admin_id == admin_id, R.alert_id == A.id))


def _mine(admin_id: int):
    """The shared alerts, and those addressed to this admin (never another's)."""
    return sa.or_(A.for_admin_id.is_(None), A.for_admin_id == admin_id)


def _window():
    return A.created_at >= _now() - timedelta(days=WINDOW_DAYS)


async def unread_count(session, admin_id: int) -> int:
    through, muted = await _state(session, admin_id)
    where = [_window(), _mine(admin_id), A.id > through, ~exists().where(R.admin_id == admin_id, R.alert_id == A.id)]
    if muted:
        where.append(A.kind.notin_(muted))
    return int(await session.scalar(select(func.count()).select_from(A).where(*where)) or 0)


async def list_mine(session, admin_id: int, *, unread: bool, kind: Optional[str], before: Optional[int], limit: int,
                    include_muted: bool) -> dict:
    through, muted = await _state(session, admin_id)
    is_read = _read_expr(admin_id, through)
    where = [_mine(admin_id)]
    if unread:
        where += [_window(), sa.not_(is_read)]
    if kind:
        where.append(A.kind == kind)
    elif muted and not include_muted:
        where.append(A.kind.notin_(muted))
    if before:
        where.append(A.id < before)
    rows = (await session.execute(
        select(A, is_read.label("is_read")).where(*where).options(joinedload(A.club)).order_by(A.id.desc()).limit(limit + 1)
    )).all()
    more = len(rows) > limit
    rows = rows[:limit]
    items = [{**alerts.to_dict(a), "read": bool(r) or a.created_at < _now() - timedelta(days=WINDOW_DAYS)} for a, r in rows]
    out = {"items": items, "next_before": items[-1]["id"] if more and items else None,
           "unread": await unread_count(session, admin_id), "muted_kinds": muted}
    if not before:
        # Batch 20 (NT1/NT2 "All" count): this view's alerts of the last WINDOW_DAYS, on the first page only.
        total_where = [w for w in where] + [_window()]
        out["total"] = int(await session.scalar(select(func.count()).select_from(A).where(*total_where)) or 0)
    return out


async def mark_read(session, admin_id: int, alert_id: int) -> None:
    if not await session.scalar(select(A.id).where(A.id == alert_id, _mine(admin_id))):
        raise CustomHTTPException(404, message="Alert not found", error_code="ALERT_NOT_FOUND")
    await session.execute(pg_insert(R.__table__).values(admin_id=admin_id, alert_id=alert_id, read_at=_now())
                          .on_conflict_do_nothing())


async def mark_all_read(session, admin_id: int, *, kind: Optional[str] = None) -> int:
    """Everything (or one kind) read for this admin. Returns how many were unread."""
    before = await unread_count(session, admin_id)
    if kind:
        through, _ = await _state(session, admin_id)
        ids = select(A.id).where(_window(), _mine(admin_id), A.id > through, A.kind == kind,
                                 ~exists().where(R.admin_id == admin_id, R.alert_id == A.id))
        await session.execute(pg_insert(R.__table__).from_select(["admin_id", "alert_id"],
                              select(sa.literal(admin_id), ids.subquery().c.id)).on_conflict_do_nothing())
    else:
        top = int(await session.scalar(select(func.max(A.id))) or 0)
        await session.execute(pg_insert(AdminAlertState.__table__).values(admin_id=admin_id, read_through_id=top, updated_at=_now())
                              .on_conflict_do_update(index_elements=["admin_id"],
                                                     set_={"read_through_id": sa.func.greatest(AdminAlertState.read_through_id, top),
                                                           "updated_at": _now()}))
        await session.execute(delete(R).where(and_(R.admin_id == admin_id, R.alert_id <= top)))
    after = await unread_count(session, admin_id)
    return max(0, before - after)


async def set_muted(session, admin_id: int, kinds: list[str]) -> list[str]:
    unknown = sorted(set(kinds) - set(alerts.KINDS))
    if unknown:
        raise CustomHTTPException(422, message=f"Unknown kinds: {', '.join(unknown)[:200]}", error_code="UNKNOWN_KIND")
    clean = sorted(set(kinds))
    await session.execute(pg_insert(AdminAlertState.__table__).values(admin_id=admin_id, muted_kinds=clean, updated_at=_now())
                          .on_conflict_do_update(index_elements=["admin_id"], set_={"muted_kinds": clean, "updated_at": _now()}))
    return clean


async def prefs(session, admin_id: int) -> dict:
    _, muted = await _state(session, admin_id)
    return {"muted_kinds": muted, "kinds": [{"kind": k, "description": d, "muted": k in muted} for k, d in alerts.KINDS.items()]}
