from datetime import date
from typing import Optional

from fastapi import APIRouter, Query, Response

from app.api.contacts import service
from app.api.contacts.schemas import ContactGroup, ContactsPage
from app.core.auth.dependencies import ClubAuth
from app.core.utils import spreadsheet
from app.core.utils.spreadsheet import FormatQuery
from app.db.core import SessionDep

router = APIRouter(prefix="/clubs/contacts")


@router.get("", summary="The club's contact book")
async def contacts(
    session: SessionDep, user: ClubAuth,
    q: Optional[str] = Query(None, max_length=120), event_id: Optional[int] = Query(None), attended: Optional[bool] = Query(None),
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
    since: Optional[date] = Query(None, description="Events that ended on or after this day"),
    until: Optional[date] = Query(None, description="Events that ended on or before this day"),
    sort: Optional[str] = Query(None, pattern="^(recent|name|email|event)$", description="recent (default), name, email or event"),
    order: Optional[str] = Query(None, pattern="^(asc|desc)$"),
    with_groups: bool = Query(True, description="false: leave `groups` empty (page them at /contacts/groups)"),
) -> ContactsPage:
    """What retention kept of each event's guests -- only events whose club
    switched on "keep contacts" at close-out: name, email, phone, role, and
    whether they came."""
    return ContactsPage(**await service.page(session, user.club.id, q=q, event_id=event_id, attended=attended, page=page, page_size=page_size, since=since, until=until, sort=sort, order=order, with_groups=with_groups))


@router.get("/groups", summary="The contact book's groups (one per event), newest first, a page at a time")
async def contact_groups(session: SessionDep, user: ClubAuth, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> list[ContactGroup]:
    return [ContactGroup(**g) for g in await service.groups(session, user.club.id, limit=limit, offset=offset)]


@router.get("/export.csv", summary="The contact book as a file (CSV or Excel)")
async def export(session: SessionDep, user: ClubAuth, q: Optional[str] = Query(None, max_length=120), event_id: Optional[int] = Query(None), attended: Optional[bool] = Query(None),
                 since: Optional[date] = Query(None), until: Optional[date] = Query(None), fmt: FormatQuery = "csv") -> Response:
    if fmt == "xlsx":
        path = await service.export_xlsx(session, user.club.id, q=q, event_id=event_id, attended=attended, since=since, until=until)
        return spreadsheet.xlsx_response(path, "contacts.xlsx")
    body = await service.export_csv(session, user.club.id, q=q, event_id=event_id, attended=attended, since=since, until=until)
    return Response(content=body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="contacts.csv"'})
