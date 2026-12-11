"""The Avatars page (G16, D28, AV1): every avatar with how many people use
it, hidden or shown, in the order offered; hide, show, reorder.

People per avatar is one GROUP BY on ix_user_profiles_avatar (partial: only
profiles that picked one), kept USAGE_SECONDS: at a crore of profiles it is
an index-only pass over the pickers, too much to repeat on every visit.
Reordering is one UPDATE ... FROM unnest for the whole list.
"""
from __future__ import annotations

from typing import Optional

import sqlalchemy as sa
from sqlalchemy import func, select

from app.api import hot_reads
from app.api.users.models import UserAvatars, UserProfiles
from app.response import CustomHTTPException

USAGE_SECONDS = 600.0
USAGE_KEY = ("admin-avatar-usage",)
MAX_ORDER = 500


async def _usage(session) -> dict[int, int]:
    rows = (await session.execute(
        select(UserProfiles.avatar_id, func.count())
        .where(UserProfiles.avatar_id.isnot(None), UserProfiles.is_deleted == False)  # noqa: E712
        .group_by(UserProfiles.avatar_id)
    )).all()
    return {int(a): int(n) for a, n in rows}


async def usage(session) -> dict[int, int]:
    return await hot_reads.kept(USAGE_KEY, USAGE_SECONDS, lambda: _usage(session))


PROFILES_KEY = ("admin-avatar-profiles",)


async def _profiles_total(session) -> int:
    return int(await session.scalar(
        select(func.count()).select_from(UserProfiles).where(UserProfiles.is_deleted == False)  # noqa: E712
    ) or 0)


async def profiles_total(session) -> int:
    """Profiles in all (AV1's "of N people"), kept USAGE_SECONDS like the usage."""
    return await hot_reads.kept(PROFILES_KEY, USAGE_SECONDS, lambda: _profiles_total(session))


def avatar_out(a: UserAvatars, users_count: Optional[int]) -> dict:
    """/user/avatar/list's item (batch 23): the picker's fields and the admin's."""
    return {"id": a.id, "name": a.name, "image": _image(a), "hidden": bool(a.is_hidden), "sort_order": a.position,
            "created_at": a.created_at.isoformat() if a.created_at else None, "users_count": users_count}


def _image(a: UserAvatars) -> Optional[dict]:
    try:
        return a.image if isinstance(a.image, dict) else None
    except Exception:  # noqa: BLE001
        return None


async def listing(session) -> dict:
    rows = (await session.scalars(
        select(UserAvatars).where(UserAvatars.is_deleted == False)  # noqa: E712
        .order_by(UserAvatars.position.asc().nullslast(), UserAvatars.id)
    )).all()
    used = await usage(session)
    items = [{"id": a.id, "name": a.name, "image": _image(a), "is_hidden": bool(a.is_hidden), "position": a.position,
              "people": used.get(a.id, 0)} for a in rows]
    top = max(items, key=lambda i: i["people"], default=None)
    return {
        "items": items,
        "kpis": {
            "people_using_an_avatar": sum(used.values()),
            "most_picked": {"id": top["id"], "name": top["name"], "people": top["people"]} if top and top["people"] else None,
            "hidden": sum(1 for i in items if i["is_hidden"]),
            "shown": sum(1 for i in items if not i["is_hidden"]),
        },
        "usage_cache_seconds": int(USAGE_SECONDS),
    }


async def set_hidden(session, avatar_id: int, hidden: bool) -> UserAvatars:
    row = await session.scalar(select(UserAvatars).where(UserAvatars.id == avatar_id, UserAvatars.is_deleted == False))  # noqa: E712
    if row is None:
        raise CustomHTTPException(404, message="There's no such avatar.", error_code="AVATAR_NOT_FOUND")
    row.is_hidden = hidden
    return row


async def reorder(session, ids: list[int]) -> int:
    """Positions 1..n for `ids` in that order; every other avatar loses its
    position (it follows, by id)."""
    if len(ids) != len(set(ids)) or len(ids) > MAX_ORDER:
        raise CustomHTTPException(422, message="ids must be distinct, at most 500.", error_code="INVALID_ORDER")
    live = set((await session.scalars(select(UserAvatars.id).where(
        UserAvatars.id == sa.any_(sa.cast(ids, sa.ARRAY(sa.Integer))), UserAvatars.is_deleted == False))).all())  # noqa: E712
    missing = [i for i in ids if i not in live]
    if missing:
        raise CustomHTTPException(422, message=f"No such avatars: {missing[:10]}", error_code="AVATAR_NOT_FOUND")
    await session.execute(sa.update(UserAvatars).where(UserAvatars.position.isnot(None)).values(position=None)
                          .execution_options(synchronize_session=False))
    if ids:
        await session.execute(sa.text(
            "UPDATE user_avatars a SET position = o.pos FROM unnest(CAST(:ids AS integer[])) WITH ORDINALITY AS o(id, pos) "
            "WHERE a.id = o.id"), {"ids": ids})
    return len(ids)
