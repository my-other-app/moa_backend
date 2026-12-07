"""The club's contact book: what retention kept of each event's guests."""
import io
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from sqlalchemy import func, or_, select

from app.api.closeout.models import ArchivedContacts
from app.core.utils import csv_safe


def _base(club_id: int):
    return select(ArchivedContacts).where(ArchivedContacts.club_id == club_id)


def _day_start(d: date) -> datetime:
    """The day's first instant in India, as the club reads its dates."""
    return datetime.combine(d, time.min, tzinfo=timezone(timedelta(hours=5, minutes=30)))


def _filtered(club_id: int, *, q: Optional[str], event_id: Optional[int], attended: Optional[bool],
              since: Optional[date] = None, until: Optional[date] = None):
    s = _base(club_id)
    # By the day the event ended (when it was kept, for one with no end on record).
    when = func.coalesce(ArchivedContacts.event_ended_at, ArchivedContacts.created_at)
    if since is not None:
        s = s.where(when >= _day_start(since))
    if until is not None:
        s = s.where(when < _day_start(until + timedelta(days=1)))
    if q:
        pat = f"%{q.strip()}%"
        s = s.where(or_(ArchivedContacts.name.ilike(pat), ArchivedContacts.email.ilike(pat), ArchivedContacts.phone.ilike(pat), ArchivedContacts.event_name.ilike(pat)))
    if event_id is not None:
        s = s.where(ArchivedContacts.event_id == event_id)
    if attended is not None:
        s = s.where(ArchivedContacts.attended == attended)
    return s


def contact_out(c: ArchivedContacts) -> dict:
    return {
        "id": c.id, "name": c.name, "email": c.email, "phone": c.phone, "role": c.role, "attended": c.attended,
        "event_id": c.event_id, "event_name": c.event_name, "event_ended_at": c.event_ended_at, "archived_at": c.created_at,
    }


GROUPS_SECONDS = 60.0


async def groups(session, club_id: int, *, limit: Optional[int] = None, offset: int = 0) -> list:
    """Contacts arrive in groups, one event's retention run each; a group is
    the unit the organiser filters by. One GROUP BY on (club_id, event_id);
    the whole list is kept a minute per club (it changes only at a
    retention run), a page of it when `limit` is given."""
    from app.api import hot_reads

    async def build() -> list:
        rows = (await session.execute(
            select(ArchivedContacts.event_id, ArchivedContacts.event_name, func.max(ArchivedContacts.event_ended_at), func.max(ArchivedContacts.created_at), func.count())
            .where(ArchivedContacts.club_id == club_id).group_by(ArchivedContacts.event_id, ArchivedContacts.event_name)
            .order_by(func.max(ArchivedContacts.created_at).desc(), ArchivedContacts.event_id.desc())
        )).all()
        return [{"event_id": eid, "event_name": name, "event_ended_at": ended, "archived_at": archived, "contacts": n} for eid, name, ended, archived, n in rows]

    every = await hot_reads.kept(("contact-groups", club_id), GROUPS_SECONDS, build)
    return every[offset:offset + limit] if limit is not None else every


#: The contact book's orders: newest event first (the default), name, email, event.
CONTACT_SORTS = ("recent", "name", "email", "event")


def contact_order(sort: Optional[str], order: Optional[str]) -> tuple:
    A = ArchivedContacts
    if sort not in CONTACT_SORTS or sort == "recent":
        return (A.created_at.asc(), A.name) if order == "asc" else (A.created_at.desc(), A.name)
    column = {"name": func.lower(A.name), "email": func.lower(A.email), "event": func.lower(A.event_name)}[sort]
    return (column.desc().nulls_last(), A.id.desc()) if order == "desc" else (column.asc().nulls_last(), A.id.asc())


async def page(session, club_id: int, *, q: Optional[str] = None, event_id: Optional[int] = None, attended: Optional[bool] = None, page: int = 1, page_size: int = 50,
               since: Optional[date] = None, until: Optional[date] = None, sort: Optional[str] = None, order: Optional[str] = None,
               with_groups: bool = True) -> dict:
    s = _filtered(club_id, q=q, event_id=event_id, attended=attended, since=since, until=until)
    total = await session.scalar(select(func.count()).select_from(s.subquery())) or 0
    page = max(1, page)
    page_size = max(1, min(page_size, 200))
    rows = list((await session.scalars(s.order_by(*contact_order(sort, order)).limit(page_size).offset((page - 1) * page_size))).all())
    return {"items": [contact_out(c) for c in rows], "total": total, "page": page, "page_size": page_size,
            # Left out (empty) with with_groups=false: GET /contacts/groups pages them.
            "groups": await groups(session, club_id) if with_groups else []}


EXPORT_HEADERS = ["Name", "Email", "Phone", "Role", "Attended", "Event", "Event ended", "Kept on"]


async def export_rows(session, club_id: int, *, q: Optional[str] = None, event_id: Optional[int] = None, attended: Optional[bool] = None,
                      since: Optional[date] = None, until: Optional[date] = None):
    """The contacts the filters keep, a row each (typed: whether they came as
    yes or no, the times as datetimes). The CSV and the workbook are both written
    from it."""
    rows = list((await session.scalars(_filtered(club_id, q=q, event_id=event_id, attended=attended, since=since, until=until).order_by(ArchivedContacts.event_name, ArchivedContacts.name))).all())
    return ([c.name, c.email or "", c.phone or "", c.role, bool(c.attended), c.event_name, c.event_ended_at, c.created_at] for c in rows)


def _csv_cell(v):
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, datetime):
        return v.isoformat()
    return "" if v is None else v


async def export_csv(session, club_id: int, *, q: Optional[str] = None, event_id: Optional[int] = None, attended: Optional[bool] = None,
                     since: Optional[date] = None, until: Optional[date] = None) -> str:
    """A table as a file: CSV opens anywhere."""
    out = io.StringIO()
    w = csv_safe.writer(out)
    w.writerow(EXPORT_HEADERS)
    for row in await export_rows(session, club_id, q=q, event_id=event_id, attended=attended, since=since, until=until):
        w.writerow([_csv_cell(v) for v in row])
    return out.getvalue()


async def export_xlsx(session, club_id: int, *, q: Optional[str] = None, event_id: Optional[int] = None, attended: Optional[bool] = None,
                      since: Optional[date] = None, until: Optional[date] = None) -> str:
    """The same rows as an .xlsx file on disk; the caller sends it and
    removes it (app/core/utils/spreadsheet.py)."""
    from app.core.utils import spreadsheet

    rows = await export_rows(session, club_id, q=q, event_id=event_id, attended=attended, since=since, until=until)
    return await spreadsheet.write_xlsx(rows, title="Contacts", headers=EXPORT_HEADERS)
