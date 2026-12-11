"""Trash for badges and speakers (G28, D23, S5), the way clubs, events and
organisations already work: moved in by an admin who may delete (DESTROY),
restored by one who may moderate, listed newest first with who deleted it.

- A badge in the Trash is not awarded and not shown (its definition is
  skipped by the award checks, the lists and the profiles); its awards are
  kept, so a restore gives everyone theirs back. DELETE /badges/admin/{id}
  stays "Delete now": the definition and its awards, for good.
- A speaker in the Trash is hidden (no public page, not suggested, out of
  the admin list and the merge queue); a restore puts back the status it had.
  Event pages keep the talk, as hiding does.

Lists page by keyset on (deleted_at DESC, id DESC); both tables are small,
the partial indexes keep the lists off the live rows.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import select

from app.api.audit import service as audit
from app.response import CustomHTTPException


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(v):
    return v.isoformat() if v else None


async def _names(session, ids) -> dict[int, str]:
    from app.api.users.models import Users

    ids = {i for i in ids if i}
    if not ids:
        return {}
    rows = (await session.execute(select(Users.id, Users.full_name).where(Users.id.in_(ids)))).all()
    return {i: n for i, n in rows}


def _cursor(before: Optional[str]):
    if not before:
        return None
    try:
        at, _, ident = before.replace(" ", "+").rpartition("|")
        return datetime.fromisoformat(at), int(ident)
    except ValueError:
        raise CustomHTTPException(422, message="before is the next_before of the last page.", error_code="INVALID_CURSOR") from None


async def _page(session, model, before: Optional[str], limit: int, out):
    where = [model.deleted_at.isnot(None)]
    cur = _cursor(before)
    if cur:
        where.append(sa.tuple_(model.deleted_at, model.id) < sa.tuple_(sa.literal(cur[0]), sa.literal(cur[1])))
    rows = (await session.scalars(select(model).where(*where).order_by(model.deleted_at.desc(), model.id.desc()).limit(limit + 1))).all()
    more = len(rows) > limit
    rows = rows[:limit]
    names = await _names(session, [r.deleted_by for r in rows])
    items = [{**out(r), "deleted_at": _iso(r.deleted_at),
              "deleted_by": {"id": r.deleted_by, "name": names.get(r.deleted_by)} if r.deleted_by else None} for r in rows]
    nxt = f"{rows[-1].deleted_at.isoformat()}|{rows[-1].id}" if more and rows else None
    return {"items": items, "next_before": nxt}


# ─── Badges ────────────────────────────────────────────────────────────────


def _badge_out(b) -> dict:
    return {"id": b.id, "slug": b.slug, "name": b.name, "emoji": b.emoji, "badge_type": getattr(b.badge_type, "value", b.badge_type)}


async def badges(session, before: Optional[str], limit: int) -> dict:
    from app.api.badges.models import BadgeDefinitions

    return await _page(session, BadgeDefinitions, before, limit, _badge_out)


async def trash_badge(session, admin, badge_id: int, request=None) -> dict:
    from app.api.badges.models import BadgeDefinitions

    b = await session.scalar(select(BadgeDefinitions).where(BadgeDefinitions.id == badge_id).with_for_update())
    if b is None:
        raise CustomHTTPException(404, message="There's no such badge.", error_code="BADGE_NOT_FOUND")
    if b.deleted_at is None:
        b.deleted_at, b.deleted_by = _now(), admin.id
        await audit.record(session, actor=admin, action="badge.trash", entity_type="badge", entity_id=b.id,
                           summary=f"Moved badge “{b.name}” to the Trash", request=request)
    return {**_badge_out(b), "deleted_at": _iso(b.deleted_at)}


async def restore_badge(session, admin, badge_id: int, request=None) -> dict:
    from app.api.badges.models import BadgeDefinitions

    b = await session.scalar(select(BadgeDefinitions).where(BadgeDefinitions.id == badge_id).with_for_update())
    if b is None or b.deleted_at is None:
        raise CustomHTTPException(404, message="That badge is not in the Trash.", error_code="NOT_IN_TRASH")
    b.deleted_at, b.deleted_by = None, None
    await audit.record(session, actor=admin, action="badge.restore", entity_type="badge", entity_id=b.id,
                       summary=f"Restored badge “{b.name}”", request=request)
    return {**_badge_out(b), "deleted_at": None}


# ─── Speakers ──────────────────────────────────────────────────────────────


def _speaker_out(p) -> dict:
    return {"id": p.id, "slug": p.slug, "name": p.name, "headline": p.headline, "status": p.status, "status_before": p.status_before}


async def speakers(session, before: Optional[str], limit: int) -> dict:
    from app.api.speakers.models import SpeakerProfiles

    return await _page(session, SpeakerProfiles, before, limit, _speaker_out)


async def trash_speaker(session, admin, profile_id: int, request=None) -> dict:
    from app.api.speakers import admin as sadmin
    from app.api.speakers import service as sp
    from app.api.speakers.models import HIDDEN, MERGED, SpeakerProfiles

    p = await session.scalar(select(SpeakerProfiles).where(SpeakerProfiles.id == profile_id).with_for_update())
    if p is None:
        raise CustomHTTPException(404, message="There's no such speaker.", error_code="SPEAKER_NOT_FOUND")
    if p.status == MERGED:
        raise CustomHTTPException(409, message="This speaker was merged into another. Unmerge it first.", error_code="ALREADY_MERGED")
    if p.deleted_at is None:
        # Marked and logged first: set_status commits, and takes these with it.
        p.status_before, p.deleted_at, p.deleted_by = p.status, _now(), admin.id
        await audit.record(session, actor=admin, action="speaker.trash", entity_type="speaker_profile", entity_id=p.id,
                           summary=f"Moved speaker {p.name} to the Trash"[:255], request=request)
        await sadmin.set_status(session, p, HIDDEN, sp.admin_actor(admin))
    return {**_speaker_out(p), "deleted_at": _iso(p.deleted_at)}


async def restore_speaker(session, admin, profile_id: int, request=None) -> dict:
    from app.api.speakers import admin as sadmin
    from app.api.speakers import service as sp
    from app.api.speakers.models import ACTIVE, SpeakerProfiles

    p = await session.scalar(select(SpeakerProfiles).where(SpeakerProfiles.id == profile_id).with_for_update())
    if p is None or p.deleted_at is None:
        raise CustomHTTPException(404, message="That speaker is not in the Trash.", error_code="NOT_IN_TRASH")
    back = p.status_before or ACTIVE
    p.deleted_at, p.deleted_by, p.status_before = None, None, None
    await audit.record(session, actor=admin, action="speaker.restore", entity_type="speaker_profile", entity_id=p.id,
                       summary=f"Restored speaker {p.name}"[:255], request=request)
    await sadmin.set_status(session, p, back, sp.admin_actor(admin))
    return {**_speaker_out(p), "deleted_at": None}


# ─── Delete for good (batch 22, S5) ────────────────────────────────────────

#: What may be deleted for good from the Trash, and where its row lives.
PURGE_KINDS = ("club", "event", "org", "speaker")


def _purge_model(kind: str):
    if kind == "club":
        from app.api.clubs.models import Clubs

        return Clubs
    if kind == "event":
        from app.api.events.models import Events

        return Events
    if kind == "org":
        from app.api.orgs.models import Organizations

        return Organizations
    from app.api.speakers.models import SpeakerProfiles

    return SpeakerProfiles


async def references(session, table: str, ident: int, *, first: int = 5) -> list[str]:
    """The tables that still point at row `ident` of `table` through a
    foreign key, the first few. One `EXISTS … LIMIT 1` per referencing
    column (each foreign key's own index where there is one), stopping
    after `first` hits: never a count, never a table read into memory."""
    fks = (await session.execute(sa.text(
        """
        SELECT c.conrelid::regclass::text AS tbl, a.attname AS col
        FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
        WHERE c.contype = 'f' AND c.confrelid = CAST(:t AS regclass) AND array_length(c.conkey, 1) = 1
        ORDER BY 1, 2
        """
    ), {"t": table})).all()
    found: list[str] = []
    for tbl, col in fks:
        # A row pointing at itself (a self-reference) is not a reason to refuse.
        own = " AND id <> :i" if tbl == table else ""
        hit = await session.scalar(sa.text(f'SELECT 1 FROM {tbl} WHERE "{col}" = :i{own} LIMIT 1'), {"i": ident})
        if hit and tbl not in found:
            found.append(tbl)
            if len(found) >= first:
                break
    return found


async def purge(session, admin, kind: str, ident: int, reason: str, request=None) -> dict:
    """Delete one Trash item for good (owner only, a reason required,
    audited). Only from the Trash: a live item is refused. Anything still
    pointing at it (an event's registrations, a club's events, a talk on an
    event page…) refuses the delete with 409 STILL_REFERENCED and names the
    first few tables, so no money, ticket or history row loses what it is
    about. The audit entry keeps the name, the reason and when."""
    from sqlalchemy.exc import IntegrityError

    model = _purge_model(kind)
    row = await session.scalar(select(model).where(model.id == ident).with_for_update()
                               .execution_options(include_deleted=True))
    trashed = row is not None and (row.deleted_at is not None if kind == "speaker" else bool(row.is_deleted))
    if not trashed:
        raise CustomHTTPException(404, message="That isn't in the Trash.", error_code="NOT_IN_TRASH")
    name = getattr(row, "name", None) or getattr(row, "display_name", None) or f"#{ident}"
    held = await references(session, model.__tablename__, ident)
    if held:
        raise CustomHTTPException(
            409, message=f"“{name}” can't be deleted for good: other records still point at it ({', '.join(held)}).",
            error_code="STILL_REFERENCED", errors={"tables": held},
        )
    now = _now()
    try:
        async with session.begin_nested():
            await session.execute(sa.delete(model).where(model.id == ident).execution_options(include_deleted=True))
    except IntegrityError:
        raise CustomHTTPException(409, message=f"“{name}” can't be deleted for good: something was linked to it just now.",
                                  error_code="STILL_REFERENCED", errors={"tables": []}) from None
    entity_type = "speaker_profile" if kind == "speaker" else kind
    await audit.record(session, actor=admin, action=f"{kind}.purge", entity_type=entity_type, entity_id=ident,
                       summary=f"Deleted {kind} “{name}” for good: {reason}"[:255],
                       details={"reason": reason, "name": name}, request=request)
    return {"kind": kind, "id": ident, "name": name, "removed_for_good_at": now.isoformat(), "reason": reason}
