"""Reading the audit log, and the admin-wide notification log."""

from datetime import date, datetime
from typing import Any, Optional

from fastapi import APIRouter, Query, Request
from pydantic import Field

from app.api.audit import service
from app.core.auth.dependencies import AdminAuth
from app.core.auth.permissions import ExportDataAuth
from app.core.response.base_model import CustomBaseModel
from app.core.response.pagination import (
    PaginatedResponse,
    PaginationParams,
    paginated_response,
)
from app.db.core import SessionDep

router = APIRouter(prefix="/admin", tags=["admin"])


class AuditActorResponse(CustomBaseModel):
    id: int | None = Field(None)
    full_name: str | None = Field(None)
    email: str | None = Field(None)
    # Their picture (reports.service.avatar): a club account's logo, else the
    # photo they uploaded, else the avatar they picked; null once the
    # account is gone. An image's links by size ({"thumbnail", ...}).
    avatar: dict | None = Field(None)


class AuditLogResponse(CustomBaseModel):
    id: int = Field(...)
    action: str = Field(...)
    entity_type: str | None = Field(None)
    entity_id: str | None = Field(None)
    summary: str | None = Field(None)
    details: dict | None = Field(None)
    ip_address: str | None = Field(None)
    created_at: datetime = Field(...)
    actor: AuditActorResponse | None = Field(None)
    #: Batch 21 (admin S2): the record as a person reads it, "Club · Kochi Devs".
    entity_label: Optional[str] = Field(None)


class AuditLogPage(PaginatedResponse[AuditLogResponse]):
    # The search applied, as the API read it (its words, one space apart),
    # or null for none. Always sent: a dashboard tells from it that this API
    # searches, and hides its search box from one that does not.
    search: Optional[str] = Field(None)
    #: Batch 21 (admin S2): with `since`, how many rows match on each India
    #: day from it, newest first: [{day: "2026-12-07", count}].
    days: Optional[list[dict]] = Field(None)


@router.get("/audit-log", summary="Admin action history")
async def list_audit_log(
    request: Request,
    session: SessionDep,
    pagination: PaginationParams,
    user: AdminAuth,
    action: Optional[str] = Query(None),
    entity_type: Optional[str] = Query(None),
    entity_id: Optional[str] = Query(None),
    actor_id: Optional[int] = Query(None),
    q: Optional[str] = Query(None, max_length=200, description="Words to find in who acted, the summary, the record or the reason"),
    sort: Optional[str] = Query(None, pattern="^(date|action)$", description="date (default) or action"),
    order: Optional[str] = Query(None, pattern="^(asc|desc)$", description="unset: newest first"),
    days: Optional[int] = Query(None, ge=1, le=3650, description="Only the last N days"),
    since: Optional[date] = Query(None, description="Batch 21: only from this India day on (YYYY-MM-DD); adds `days`, a count per day"),
) -> AuditLogPage:
    """
    Who did what, newest first.

    `entity_type` and `entity_id` together give the history of one record,
    which is the question asked after something goes wrong. `q` finds rows
    with every one of its words, in any case, in the actor's name or email,
    the summary, the record ("club #12") or the reason given; paged and
    counted like the rest.
    """
    from app.api.reports.service import avatar

    words = service.search_words(q)
    rows, total = await service.list_entries(
        session,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_id=actor_id,
        q=q,
        limit=pagination.limit,
        offset=pagination.offset,
        sort=sort,
        order=order,
        since=_since(days, since),
    )
    labels = await service.entity_labels(session, rows)
    items = [
        AuditLogResponse(
            id=row.id,
            action=row.action,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            summary=row.summary,
            details=row.details,
            ip_address=row.ip_address,
            created_at=row.created_at,
            actor=AuditActorResponse(
                id=row.actor_id,
                # The stored name and email survive the account being
                # deleted; the relationship does not.
                full_name=row.actor.full_name if row.actor else row.actor_name,
                email=row.actor_email,
                avatar=avatar(row.actor),
            ),
            entity_label=labels.get(row.id),
        )
        for row in rows
    ]
    page = paginated_response(items, request, schema=AuditLogResponse, total=total)
    return AuditLogPage(
        limit=page.limit, offset=page.offset, total=page.total, next=page.next, items=page.items,
        search=" ".join(words) or None,
        days=await service.per_day(session, since=_since(days, since), action=action, entity_type=entity_type, entity_id=entity_id, actor_id=actor_id, q=q) if since else None,
    )


def _since(days: Optional[int], since: Optional[date] = None):
    """The later of "the last N days" and midnight in India of `since`."""
    from datetime import timedelta, timezone
    from zoneinfo import ZoneInfo

    out = []
    if days:
        out.append(datetime.now(timezone.utc) - timedelta(days=days))
    if since:
        out.append(datetime(since.year, since.month, since.day, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc))
    return max(out) if out else None


@router.get("/audit-log/export.csv", summary="The activity log for the filters, as a CSV written from a cursor (export_data)")
async def export_audit_log(
    session: SessionDep,
    user: ExportDataAuth,
    action: Optional[str] = Query(None),
    entity_type: Optional[str] = Query(None),
    entity_id: Optional[str] = Query(None),
    actor_id: Optional[int] = Query(None),
    q: Optional[str] = Query(None, max_length=200),
    sort: Optional[str] = Query(None, pattern="^(date|action)$"),
    order: Optional[str] = Query(None, pattern="^(asc|desc)$"),
    days: Optional[int] = Query(None, ge=1, le=3650),
    request: Request = None,
):
    """The same filters as GET /admin/audit-log, every matching row, written
    to a temp file a batch at a time and sent from it (memory stays at one
    batch). The export itself is written to the log."""
    from app.core.utils import csv_export

    f = dict(action=action, entity_type=entity_type, entity_id=entity_id, actor_id=actor_id, q=q, since=_since(days))
    path = await csv_export.write_csv(service.export_rows(session, sort=sort, order=order, **f),
                                      headers=service.EXPORT_HEADERS, prefix="audit-")
    await service.record(session, actor=user, action="audit_log.export", entity_type="audit_log",
                         summary="Exported the activity log", details={k: v for k, v in f.items() if v and k != "since"} | ({"days": days} if days else {}),
                         request=request)
    await session.commit()
    return csv_export.csv_response(path, f"activity-{datetime.now().date().isoformat()}.csv", cache_control="no-store")


@router.get("/audit-log/actions", summary="Distinct audit actions")
async def list_audit_actions(session: SessionDep, user: AdminAuth) -> list[str]:
    """Powers the filter without hard-coding a list that drifts from reality."""
    return await service.distinct_actions(session)


class AdminNotificationResponse(CustomBaseModel):
    title: str | None = Field(None)
    description: str | None = Field(None)
    event_id: int | None = Field(None)
    event_name: str | None = Field(None)
    #: Batch 4 E (CA1, D32).
    club_id: int | None = Field(None)
    club_name: str | None = Field(None)
    sent_count: int = Field(0)
    read_count: int = Field(0)
    opened_pct: float | None = Field(None)
    #: Sent to BIG_SEND (1,000) phones or more.
    big: bool = Field(False)
    #: Open reports on the club or what it posted, now.
    reported: int = Field(0)
    #: The club has used its plan's announcements this month.
    at_limit: bool = Field(False)
    created_at: datetime | None = Field(None)


@router.get("/notifications", summary="Every announcement sent, across all clubs")
async def list_all_notifications(
    request: Request,
    session: SessionDep,
    pagination: PaginationParams,
    user: AdminAuth,
    club_id: Optional[int] = Query(None),
    days: int = Query(90, ge=1, le=3650, description="How far back to look, in days"),
    big: Optional[bool] = Query(None, description="Only sends to 1,000 phones or more (true), or fewer (false)"),
    q: Optional[str] = Query(None, max_length=80, description="Words in the club's name, the title or the message"),
    reported: Optional[bool] = Query(None, description="Only sends by clubs with open reports (true), or without (false)"),
):
    """
    Announcements could be sent and never reviewed: the only history endpoint
    is scoped to the calling club, so nobody could see what the platform had
    pushed to people's phones.
    """
    from app.api.audit import notifications

    items, total = await notifications.list_sent_announcements(
        session, club_id=club_id, limit=pagination.limit, offset=pagination.offset, days=days, big=big, q=q, reported=reported,
    )
    page = paginated_response(
        [AdminNotificationResponse(**item) for item in items],
        request,
        schema=AdminNotificationResponse,
        total=total,
    )
    out = page.model_dump(mode="json")
    # Batch 23 (CA1): the range's KPIs, on the first page only (kept a minute).
    out["summary"] = None
    if pagination.offset == 0:
        from app.api import hot_reads

        key = ("admin-sent-summary", club_id, days, (q or "").strip().lower()[:80], reported, big)
        out["summary"] = await hot_reads.kept(key, 60.0, lambda: notifications.summary(
            session, club_id=club_id, days=days, q=q, reported=reported, big=big))
    return out
