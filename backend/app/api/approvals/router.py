"""Registration requests' routes (docs/APPROVALS.md): the club's queue and
its decisions, and the guest's own request by its link."""
from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response

from app.api.approvals import notify as _notify  # noqa: F401 - registers the job that tells people
from app.api.approvals import service
from app.api.approvals.models import STATUSES
from app.api.approvals.schemas import (
    ApproveIn,
    ApproveOut,
    DeclineIn,
    DeclineOut,
    ReopenIn,
    ReopenOut,
    RequestClubItem,
    RequestCorrectionIn,
    TeamNoteIn,
    RequestAnswers,
    RequestAnswersIn,
    RequestPublic,
    RequestsMine,
    RequestsPage,
    ReviewSettingsIn,
    ReviewSettingsOut,
    SendOutcomesIn,
    SendOutcomesOut,
    UndecideIn,
    UndecideOut,
)
from app.api.deliveries import service as deliveries
from app.api.events.access import is_admin_user
from app.core.auth.dependencies import ClubAuth, GuestAuth
from app.core.auth.permissions import EXPORT_DATA, ensure_admin_can
from app.core.rate_limit import limiter
from app.core.utils import spreadsheet
from app.core.utils.spreadsheet import FormatQuery
from app.db.core import SessionDep
from app.response import CustomHTTPException

router = APIRouter(tags=["registration requests"])
public_router = APIRouter(tags=["registration requests"])

NO_STORE = "no-store"


def _actor(request: Request, user):
    """Who is deciding (confirm, decline, back to review): the club, never a
    platform admin. ClubAuth admits admins, so an admin reads the queue and
    exports it as they read an event's attendees, but the decisions are the
    club's. An admin acting as the club (impersonating) arrives as the club's
    own account and decides as it."""
    from app.api.club_ops.access import actor_of

    if is_admin_user(user):
        raise CustomHTTPException(
            403,
            message="Only the club can confirm, decline or put back a registration under review",
            error_code="INSUFFICIENT_PERMISSIONS",
        )
    return actor_of(request, user)


# ─── The club's (owner, admin, editor decide; door staff read: club_access.policy) ──
# Platform admins read the queue and its export for any event, as they read
# its attendees (app/api/events/access.py), and decide nothing (_actor).


@router.get("/events/registration/{event_id}/requests", summary="The event's registration requests, a page at a time")
async def list_requests(
    request: Request, session: SessionDep, user: ClubAuth, event_id: int,
    status: str = Query("pending", pattern="^(" + "|".join((*STATUSES, "all")) + ")$"),
    q: str | None = Query(None, max_length=100, description="Name, email or phone contains"),
    after: str | None = Query(None, max_length=200, description="The `next` of the page before"),
    limit: int = Query(50, ge=1, le=200),
    missing: str | None = Query(None, max_length=100, description="Missing answers: 1 for any, or a question's key"),
    sort: str = Query("submitted", pattern="^(" + "|".join(service.SORTS) + ")$", description="submitted, name or email"),
    order: str | None = Query(None, pattern="^(asc|desc)$", description="asc or desc; unset: the queue oldest first, others newest first, names A-Z"),
    decided: str | None = Query(None, pattern="^(any|approve|decline)$", description="Decided, not sent: any, approve or decline (both kinds)"),
) -> RequestsPage:
    """By when they asked (the default): pending -- the queue -- oldest first,
    any other status newest first. By name or email, A to Z; `order` turns
    any of them round. Keyset pages (`next`, valid for the same sort and
    order), the counts by status, and the places left. Door staff read it
    with contacts masked (club_access.door), and find by name or by a whole
    email or number."""
    from app.api.club_access import door

    event = await deliveries.event_for_club(session, user, event_id)
    return await service.club_list(
        session, event, status=None if status == "all" else status, q=q, after=after, limit=limit, missing=missing,
        sort=sort, order=order, whole_codes=door.viewer(request), decided=decided,
    )


@router.get("/events/registration/{event_id}/requests/decisions", summary="Batch 13: decisions per day, and a note for next time")
async def decisions_by_day(session: SessionDep, user: ClubAuth, event_id: int) -> dict:
    """Confirmed, declined and held (decided, not sent) per day in India,
    and "For next time": the busiest day, the median and 90th-percentile
    hours from request to decision, and the share left to the last days
    (approvals/decisions.py)."""
    from app.api.approvals import decisions

    event = await deliveries.event_for_club(session, user, event_id)
    return await decisions.by_day(session, event)


@router.patch("/events/registration/{event_id}/requests/{request_id}", summary="Correct a registration request")
async def correct_request(
    session: SessionDep, user: ClubAuth, event_id: int, request_id: str, body: RequestCorrectionIn,
) -> RequestClubItem:
    """Fix a person's name, email, phone or answers while their request is
    under review (or after it was decided): nothing is decided or emailed.
    A confirmed request whose registration is on the list is corrected there
    too. Owner, admin and editor (door staff read only: club_access.policy);
    a platform admin too, as they correct a registration -- a support case
    is often exactly this."""
    event = await deliveries.event_for_club(session, user, event_id)
    return await service.correct(
        session, event, request_id, user=user,
        full_name=body.full_name, email=str(body.email) if body.email is not None else None,
        phone=body.phone, answers=body.answers,
    )


@router.put("/events/registration/{event_id}/requests/{request_id}/note", summary="The team's private note on a request")
async def set_team_note(
    request: Request, session: SessionDep, user: ClubAuth, event_id: int, request_id: str, body: TeamNoteIn,
) -> RequestClubItem:
    """Write, change or clear (empty) the team's private note (E2). Seen by
    the club's team on the Review list, never by the guest; audited."""
    event = await deliveries.event_for_club(session, user, event_id)
    return await service.set_team_note(session, event, request_id, user=user, note=body.note, request=request)


@router.get("/events/registration/{event_id}/requests/export", summary="Every registration request of the event, as CSV or Excel")
async def export_requests(session: SessionDep, user: ClubAuth, event_id: int, fmt: FormatQuery = "csv") -> Response:
    """Every request, whatever its status: the person, the ticket type and
    code, the answers, when asked and decided and by whom, the decline note,
    and the payment's state. `format=xlsx` for the same rows as an Excel
    workbook. Whoever may read the queue may export it; an admin also needs
    EXPORT_DATA, as for the attendees' export."""
    ensure_admin_can(user, EXPORT_DATA)
    event = await deliveries.event_for_club(session, user, event_id)
    stem = f"{event.slug or event.id}-requests"
    if fmt == "xlsx":
        return spreadsheet.xlsx_response(await service.export_xlsx(session, event), f"{stem}.xlsx", cache_control=NO_STORE)
    from app.core.utils import csv_export

    return csv_export.csv_response(await service.export_csv_file(session, event), f"{stem}.csv", cache_control=NO_STORE)


@router.post("/events/registration/{event_id}/requests/approve", summary="Confirm registration requests")
async def approve_requests(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: ApproveIn) -> ApproveOut:
    """In queue order, never past the event's or a ticket type's places: the
    rest are skipped with a reason. A free ticket is registered now and its
    ticket emailed; a paid one gets a pay link, its place held for the
    waiting list's offer hours."""
    event = await deliveries.event_for_club(session, user, event_id)
    return await service.approve(
        session, event, ids=body.ids, all_pending=body.all_pending, limit=body.limit, actor=_actor(request, user),
    )


@router.post("/events/registration/{event_id}/requests/decline", summary="Decline registration requests")
async def decline_requests(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: DeclineIn) -> DeclineOut:
    """`ids`, or `all_pending` (the oldest `limit`, at most 500). Told by
    email, with the note, when `notify` (the default)."""
    event = await deliveries.event_for_club(session, user, event_id)
    return await service.decline(
        session, event, body.ids, all_pending=body.all_pending, limit=body.limit, notify=body.notify, note=body.note,
        actor=_actor(request, user),
    )


@router.post("/events/registration/{event_id}/requests/send-outcomes", summary="Send the decisions kept on review requests")
async def send_outcomes(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: SendOutcomesIn) -> SendOutcomesOut:
    """Decide-then-send: every confirm and decline kept on the event's
    pending requests (or on `ids`) carried out and told now -- tickets, pay
    links and decline emails. A confirmation that no longer fits is skipped
    with its reason and keeps its decision. Safe to call twice. Audited."""
    event = await deliveries.event_for_club(session, user, event_id)
    return await service.send_outcomes(session, event, body.ids, actor=_actor(request, user), request=request)


@router.post("/events/registration/{event_id}/requests/undecide", summary="Take back decisions not sent yet")
async def undecide_requests(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: UndecideIn) -> UndecideOut:
    event = await deliveries.event_for_club(session, user, event_id)
    return await service.undecide(session, event, body.ids, actor=_actor(request, user))


@router.put("/events/registration/{event_id}/requests/settings", summary="Decide-then-send on or off for the event")
async def review_settings(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: ReviewSettingsIn) -> ReviewSettingsOut:
    """On: confirms and declines are kept until `send-outcomes`. Off: each
    goes out at once. New events start with it on."""
    event = await deliveries.event_for_club(session, user, event_id)
    on = await service.set_hold_outcomes(session, event, body.hold_outcomes, actor=_actor(request, user), request=request)
    return {"hold_outcomes": on}


@router.post("/events/registration/{event_id}/requests/reopen", summary="Put declined or lapsed requests back in the queue")
async def reopen_requests(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: ReopenIn) -> ReopenOut:
    event = await deliveries.event_for_club(session, user, event_id)
    return await service.reopen(session, event, body.ids, actor=_actor(request, user))


# ─── The guest's (their link is the credential) ─────────────────────────


@public_router.get("/registration-requests/mine", summary="The signed-in person's registration requests")
async def my_requests(session: SessionDep, user: GuestAuth, response: Response) -> RequestsMine:
    """Guests included (the session the form handed out). Open ones first."""
    response.headers["Cache-Control"] = NO_STORE
    return {"items": await service.mine(session, user)}


@public_router.get("/registration-requests/mine/{request_id}/answers", summary="My pending request's answers (signed in)")
async def my_request_answers(session: SessionDep, user: GuestAuth, response: Response, request_id: str) -> RequestAnswers:
    """Batch 23 (W12.6): the form's questions and the answers given; 404 for
    a request that isn't the caller's."""
    response.headers["Cache-Control"] = NO_STORE
    return await service.answers_get(session, await service.mine_by_id(session, user, request_id))


@public_router.put("/registration-requests/mine/{request_id}/answers", summary="Change my pending request's answers (signed in)")
@limiter.limit("20/minute")
async def put_my_request_answers(request: Request, response: Response, session: SessionDep, user: GuestAuth, request_id: str,
                                 body: RequestAnswersIn) -> RequestAnswers:
    """Every answer, replaced and checked as the form checks it (400 naming
    each problem). 409 REQUEST_NOT_EDITABLE (`errors.reason`) once decided."""
    response.headers["Cache-Control"] = NO_STORE
    return await service.answers_put(session, await service.mine_by_id(session, user, request_id), body.answers)


@public_router.get("/registration-requests/{token}/answers", summary="A pending request's answers, by its link")
@limiter.limit("30/minute")
async def request_answers(request: Request, response: Response, session: SessionDep, token: str) -> RequestAnswers:
    """The status link's token is the credential (as GET /registration-requests/{token})."""
    response.headers["Cache-Control"] = NO_STORE
    return await service.answers_get(session, await service.by_token(session, token))


@public_router.put("/registration-requests/{token}/answers", summary="Change a pending request's answers, by its link")
@limiter.limit("20/minute")
async def put_request_answers(request: Request, response: Response, session: SessionDep, token: str, body: RequestAnswersIn) -> RequestAnswers:
    response.headers["Cache-Control"] = NO_STORE
    return await service.answers_put(session, await service.by_token(session, token), body.answers)


@public_router.get("/registration-requests/{token}", summary="A registration request, by its link")
@limiter.limit("30/minute")
async def get_request(request: Request, response: Response, session: SessionDep, token: str) -> RequestPublic:
    response.headers["Cache-Control"] = NO_STORE
    return await service.view(session, await service.by_token(session, token))


@public_router.post("/registration-requests/{token}/withdraw", summary="Withdraw a registration request")
@limiter.limit("10/minute")
async def withdraw_request(request: Request, response: Response, session: SessionDep, token: str) -> RequestPublic:
    """A pending request, or a confirmed paid one not paid yet (its held place
    goes back). 409 REQUEST_NOT_WITHDRAWABLE for anything else, with the
    request as it stands in `errors.request`."""
    response.headers["Cache-Control"] = NO_STORE
    req = await service.withdraw(session, token)
    return await service.view(session, req)
