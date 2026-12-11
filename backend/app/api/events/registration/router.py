import logging
import os
from fastapi import APIRouter, BackgroundTasks, Form, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import select
from starlette.background import BackgroundTask

from app.api.approvals.schemas import RegistrationApprovalResponse
from app.api.events.registration.schemas import (
    AddAttendeeRequest,
    ImportLogSummary,
    RegistrationUpdateRequest,
    EventRegistrationDetailResponse,
    EventRegistrationPublicMin,
    EventRegistrationRequest,
    EventRegistrationResponse,
    EventAnalyticsResponse,
    SetRoleRequest,
    SetWinnerRequest,
)
from app.core.auth.dependencies import AdminAuth, ClubAuth, OptionalUserAuth
from app.api.club_access import door
from app.core.auth.permissions import EXPORT_DATA, ContentAuth, ensure_admin_can
from app.db.core import SessionDep
from app.api.users.models import UserTypes
from app.api.users import service as user_service
from app.response import CustomHTTPException, ErrorResponse
from app.api.auth import service as auth_service
from app.api.events.registration import export, service
from app.api.events.access import is_admin_user
from app.api.templates_audience import RegistrationRole
from app.api.events.models import Events
from app.api.schemas import BackgroundTaskLogResponseSchema
from app.api.service import create_background_task_log
from app.core.response.pagination import (
    PaginatedResponse,
    PaginationParams,
    paginated_response,
)
from app.core.utils.excel import read_excel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/registration")


@router.post("/{event_id}/register", summary="Register for an event")
async def register_event(
    request: Request,
    background_tasks: BackgroundTasks,
    registration: EventRegistrationRequest,
    event_id: int | str,
    user: OptionalUserAuth,
    session: SessionDep = SessionDep,
    ref: str | None = Query(None, max_length=16, description="A tracking link's code, so the sign-up is credited to it"),
) -> EventRegistrationResponse | RegistrationApprovalResponse:
    """Register the signed-in caller, or anyone at all from the public form.

    Without a sign-in, the caller has shown nothing but that they can type an
    address. They get a fresh guest of their own for this one registration,
    and a session for that guest only: it reaches what this request made and
    nothing else. Handing over the guest that already had the address, as
    this did, gave its tickets, payments and profile to whoever typed it.
    The guests are folded into the app account once the address's owner
    signs in to the app with Google or Apple (users.service.merge_guest_into_user).

    An event whose club confirms each registration (docs/APPROVALS.md) makes
    a request instead, for a client that says it knows them
    (`accepts_approval: true`); any other gets 409 APPROVAL_REQUIRED. Someone
    already registered is answered as before, whichever client."""
    response = {}
    registration.email = registration.email.strip()
    # Batch 24: a referral's code, at most 20 an hour per address (over: the
    # sign-up goes through, credited to nobody); the device and address, hashed,
    # for the referral checks (app/api/referrals).
    ref = await _referral_ref(session, request, registration, ref)
    if registration.club_updates_whatsapp:
        # The club's updates on WhatsApp need a number it can reach: said now, before anything is kept.
        from app.api.club_whatsapp import consent

        consent.require_number(registration.phone)

    if (
        user is not None
        and user.user_type == UserTypes.guest
        and not user_service.emails_match(user.email, registration.email)
    ):
        # A guest's session is only the receipt of an earlier registration in
        # this browser. With another address it is someone else signing up
        # here, and their ticket must not land on the first person's account.
        user = None

    approval_event = await _live_event(session, event_id)
    from app.api.guidelines import service as guidelines

    if approval_event is not None:
        # "I agree to the guidelines", when the event asks (before anything is kept).
        guidelines.check(approval_event, registration.agrees_to_guidelines)
    if approval_event is not None and approval_event.requires_approval:
        answered = await _request_instead(session, background_tasks, approval_event, registration, user, ref)
        if answered is not None:
            return answered

    if user is None:
        event = await service.resolve_event(session, event_id)
        if await user_service.email_has_club_account(session, registration.email):
            raise CustomHTTPException(
                400,
                "This email belongs to a club's account. Register with your own email.",
                error_code="CLUB_EMAIL",
            )
        # The address's lock first, as every registration takes it: retiring
        # an abandoned registration writes the event's row (going_count), and
        # taking that before the lock, while a double submit holds the lock
        # and waits for the row, was a deadlock.
        await service.hold_address(session, event.id, registration.email)
        existing = await service.live_registration_for_email(session, event.id, registration.email)
        if existing is not None and not await service.retire_if_abandoned(session, event, existing):
            return await _already_registered(session, background_tasks, event, existing)
        user = await user_service.new_guest(
            session,
            full_name=registration.full_name,
            email=registration.email,
            phone=registration.phone,
        )
        claim_existing = False
    else:
        claim_existing = True
        if user.user_type != UserTypes.guest:
            if not user_service.emails_match(registration.email, user.email):
                raise CustomHTTPException(
                    400, "Email does not match with the logged in user email", error_code="EMAIL_MISMATCH"
                )
            registration.email = user.email
    # Merge organization into additional_details if provided
    additional_details = registration.additional_details or {}
    if registration.organization:
        additional_details["organization"] = registration.organization

    register_data = await service.register_event(
        session=session,
        background_tasks=background_tasks,
        full_name=registration.full_name,
        email=registration.email,
        phone=registration.phone,
        user_id=user.id,
        event_id=event_id,
        additional_details=additional_details if additional_details else None,
        tracking_ref=ref,
        utm=registration.utm.kept() if registration.utm else None,
        store_picks=registration.store,
        claim_existing=claim_existing,
        # Only when the form said either way: a client that never shows the
        # box (the app, for now) leaves an earlier answer alone.
        whatsapp_opt_in=registration.whatsapp_opt_in if "whatsapp_opt_in" in registration.model_fields_set else None,
        ticket_type_id=registration.ticket_type_id,
        discount_code=registration.discount_code,
        ticket_key=registration.ticket_key,
        use_wallet=bool(registration.use_wallet),
    )
    if registration.club_updates_whatsapp:
        from app.api.club_whatsapp import consent

        register_data["club_updates_whatsapp"] = await consent.from_registration(
            session, register_data.get("event_registration_id"), True,
        )
    if not claim_existing:
        response["auth_token"] = await auth_service.create_access_refresh_tokens(user)
    if approval_event is not None and register_data.get("event_registration_id"):
        await guidelines.record(
            session, approval_event, email=registration.email, user_id=user.id,
            registration_id=register_data.get("event_registration_id"),
        )
    response = {**response, **register_data}
    return response


#: Registrations carrying a referral's code, per address (batch 24).
REF_PER_ADDRESS = "20/hour"


async def _referral_ref(session, request: Request, registration: EventRegistrationRequest, ref: str | None) -> str | None:
    """The code this sign-up carries (body, else query); a guest's referral
    link's is dropped once the address has sent REF_PER_ADDRESS codes this
    hour (a club's own tracking links are never dropped). Also notes the
    request's device and address, hashed, for the referral checks."""
    from limits import parse

    from app.api.referrals import service as referrals
    from app.core.net import client_address
    from app.core.rate_limit import limiter

    code = (registration.ref or ref or "").strip() or None
    address = client_address(request) or "unknown"
    referrals.context.set({"device": referrals.keyed_hash(registration.device_id), "ip": referrals.keyed_hash(address)})
    if code and limiter.enabled and not limiter.limiter.hit(parse(REF_PER_ADDRESS), "register:ref:address", address):
        from app.api.guest_posters.links import GUEST
        from app.api.links import service as links

        link = await links.by_code(session, code)
        if link is not None and link.kind == GUEST:
            logger.info("register: a referral code dropped, over %s for one address", REF_PER_ADDRESS)
            return None
    return code


async def _live_event(session, event_id: int | str):
    """The live event an id or slug names, or None (the usual path answers for a missing one)."""
    try:
        return await service.resolve_event(session, event_id)
    except CustomHTTPException:
        return None


async def _request_instead(session, background_tasks, event: Events, registration: EventRegistrationRequest, user, ref):
    """On an event whose club confirms each registration: a request
    (app/api/approvals), the 409 for an address already on the list, or None
    for a signed-in person registered already, whom the usual path answers
    (ALREADY_REGISTERED, or back to pay)."""
    from app.api.approvals import service as approvals

    if user is None:
        if await user_service.email_has_club_account(session, registration.email):
            raise CustomHTTPException(
                400, "This email belongs to a club's account. Register with your own email.", error_code="CLUB_EMAIL",
            )
        # The address's lock first, as the usual path takes it (see below).
        await service.hold_address(session, event.id, registration.email)
        existing = await service.live_registration_for_email(session, event.id, registration.email)
        if existing is not None and not await service.retire_if_abandoned(session, event, existing):
            return await _already_registered(session, background_tasks, event, existing)
    else:
        if user.user_type != UserTypes.guest:
            if not user_service.emails_match(registration.email, user.email):
                raise CustomHTTPException(
                    400, "Email does not match with the logged in user email", error_code="EMAIL_MISMATCH"
                )
            registration.email = user.email
        if await service.existing_registration(session, event.id, user.id, registration.email) is not None:
            return None
    if not registration.accepts_approval:
        raise CustomHTTPException(
            409,
            message="This event reviews every registration. Update the app, or register on myotherapp.in.",
            error_code="APPROVAL_REQUIRED",
        )
    if registration.store:
        # A request holds nothing from the shelf: there is nothing to pay
        # for until the club confirms the place. Refused rather than dropped,
        # so nobody believes they bought something they did not.
        raise CustomHTTPException(
            422, message="Add-ons can't be picked when registrations are reviewed.",
            error_code="ADD_ONS_NOT_ALLOWED", errors={"store": "Not with a request."},
        )
    answers = dict(registration.additional_details or {})
    if registration.organization:
        answers["organization"] = registration.organization
    done = await approvals.submit(
        session, event, full_name=registration.full_name, email=registration.email, phone=registration.phone,
        user=user, answers=answers or None, ticket_type_id=registration.ticket_type_id,
        ticket_key=registration.ticket_key,
        discount_code=registration.discount_code, whatsapp_opt_in=bool(registration.whatsapp_opt_in),
        club_updates_whatsapp=bool(registration.club_updates_whatsapp), tracking_ref=ref,
        utm=registration.utm.kept() if registration.utm else None,
    )
    req = done.request
    from app.api.guidelines import service as guidelines

    await guidelines.record(session, event, email=registration.email, user_id=req.user_id, request_id=req.id)
    out = {
        "approval": {
            "id": req.id, "status": req.status, "submitted_at": req.submitted_at,
            "token": req.token if done.owner else None,
            "status_url": approvals.status_url(req.token) if done.owner else None,
        },
        "event_registration_id": None,
        "event_id": event.id,
        "event_name": event.name,
    }
    if done.guest is not None:
        # The guest this request made, as a registration's: a session for it alone.
        out["auth_token"] = await auth_service.create_access_refresh_tokens(done.guest)
    return RegistrationApprovalResponse(**out)


async def _already_registered(session, background_tasks, event: Events, existing) -> JSONResponse:
    """The 409 for an address already on this event's list from the public
    form. A ticket already issued goes out again to the address it went to,
    which belongs to whoever owns the address, not necessarily the caller."""
    if event.has_fee and not existing.is_paid:
        return ErrorResponse(service.AWAITING_PAYMENT, error_code="REGISTRATION_AWAITING_PAYMENT").get_response(409)
    try:
        from app.api.deliveries import service as deliveries

        await deliveries.resend_ticket(session, event, existing, background_tasks)
    except Exception:
        logger.exception("The ticket could not be queued again for registration %s", existing.id)
        await session.rollback()
    # Returned rather than raised, so the resend queued above still runs.
    return ErrorResponse(service.ALREADY_REGISTERED, error_code="ALREADY_REGISTERED").get_response(409)


@router.get("/{event_id}/counts", summary="The guest list's chips in one answer: everyone, checked in, paid, by role, missing answers, not reached")
async def guest_counts(user: ClubAuth, event_id: int, session: SessionDep = SessionDep) -> dict:
    return await service.guest_counts(session, user_id=user.id, event_id=event_id, as_admin=is_admin_user(user))


@router.get("/{event_id}/list", summary="Get event registration details")
async def list_event_registration(
    request: Request,
    user: ClubAuth,
    pagination: PaginationParams,
    event_id: int,
    is_attended: bool | None = Query(None),
    is_paid: bool | None = Query(None),  # Changed to None to show all by default
    has_app: bool | None = Query(None, description="true: signed in to the MyOtherApp app on a phone; false: not"),
    search: str | None = Query(None, description="Search by name, email, phone or ticket ID"),
    role: RegistrationRole | None = Query(None),
    delivery: str | None = Query(None, pattern="^(not_delivered)$", description="Only guests not reached on any channel"),
    missing: str | None = Query(None, max_length=100, description="Missing answers: 1 for any, or a question's key"),
    walk_up: bool | None = Query(None, description="true: only walk-ups made at the door; false: none of them"),
    sort: str = Query("name", pattern="^(name|email|registered|checked_in)$", description="name, email, registered or checked_in"),
    order: str | None = Query(None, pattern="^(asc|desc)$", description="asc or desc; unset: names A-Z, dates newest first"),
    session: SessionDep = SessionDep,
) -> PaginatedResponse[EventRegistrationPublicMin]:
    result, total = await service.list_event_registrations(
        session,
        user_id=user.id,
        event_id=event_id,
        is_attended=is_attended,
        is_paid=is_paid,
        has_app=has_app,
        limit=pagination.limit,
        offset=pagination.offset,
        search=search,
        as_admin=is_admin_user(user),
        role=role,
        delivery=delivery,
        missing=missing,
        walk_up=walk_up,
        sort=sort,
        order=order,
        whole_codes=door.viewer(request),
    )
    return paginated_response(result, request, EventRegistrationPublicMin, total=total)


@router.get("/{event_id}/attendees", summary="Get event attendees list (checked-in only)")
async def list_event_attendees(
    request: Request,
    user: ClubAuth,
    pagination: PaginationParams,
    event_id: int,
    search: str | None = Query(None, description="Search by name, email or ticket ID"),
    sort: str = Query("name", pattern="^(name|email|registered|checked_in)$", description="name, email, registered or checked_in"),
    order: str | None = Query(None, pattern="^(asc|desc)$", description="asc or desc; unset: names A-Z, dates newest first"),
    session: SessionDep = SessionDep,
) -> PaginatedResponse[EventRegistrationPublicMin]:
    """List only attendees who have checked in (is_attended=True)."""
    result, total = await service.list_event_registrations(
        session,
        user_id=user.id,
        event_id=event_id,
        is_attended=True,  # Always filter for attended only
        is_paid=None,
        limit=pagination.limit,
        offset=pagination.offset,
        search=search,
        as_admin=is_admin_user(user),
        sort=sort,
        order=order,
        whole_codes=door.viewer(request),
    )
    return paginated_response(result, request, EventRegistrationPublicMin, total=total)


@router.get("/{event_id}/analytics", summary="Get event analytics")
async def get_event_analytics(
    user: ClubAuth,
    event_id: int,
    session: SessionDep = SessionDep,
) -> EventAnalyticsResponse:
    return await service.get_event_analytics(
        session,
        user_id=user.id,
        event_id=event_id,
        as_admin=is_admin_user(user),
    )


@router.get("/{event_id}/export", summary="Export event registrations")
async def export_event_registrations(
    user: ClubAuth,
    event_id: int,
    is_attended: bool | None = Query(None),
    is_paid: bool | None = Query(None, description="true for paid guests only, false for unpaid only; everyone when left out"),
    has_app: bool | None = Query(None, description="true: guests signed in to the app; false: the rest; everyone when left out"),
    session: SessionDep = SessionDep,
) -> FileResponse:
    """The guest list as an .xlsx: a column per answer to the event's own
    questions. Written from a server-side cursor on a worker thread, and
    streamed from disk (export.py).

    For an admin it is a data export (EXPORT_DATA): one file carries every
    guest's name, email, phone and answers."""
    ensure_admin_can(user, EXPORT_DATA)
    path = await export.write_export(
        session, user.id, event_id, is_attended=is_attended, is_paid=is_paid, has_app=has_app, as_admin=is_admin_user(user)
    )
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"event_{event_id}_registrations.xlsx",
        background=BackgroundTask(os.remove, path),
    )


@router.get(
    "/{event_id}/info/{registration_id}",
    summary="Get event registration details",
)
async def get_event_registration(
    request: Request,
    user: ClubAuth,
    event_id: int,
    registration_id: str,
    session: SessionDep = SessionDep,
) -> EventRegistrationDetailResponse:
    result = await service.get_registration(
        session,
        user_id=user.id,
        event_id=event_id,
        registration_id=registration_id,
        as_admin=is_admin_user(user),
    )
    return jsonable_encoder(await _with_deliveries(session, result))


async def _with_deliveries(session, registration) -> dict:
    """The guest in full: the record, and what was sent to them."""
    from app.api.deliveries import service as deliveries
    from app.api.deliveries.models import DeliveryKind

    out = dict(jsonable_encoder(registration))
    for kind, key in ((DeliveryKind.ticket, "ticket_deliveries"), (DeliveryKind.certificate, "certificate_deliveries")):
        sent = await deliveries.by_registration(session, registration.event_id, kind, [registration.id])
        out[key] = jsonable_encoder(sent.get(registration.id, []))
    # The required questions they haven't validly answered (app/api/missing_answers).
    from app.api.missing_answers.state import Form

    form = await session.scalar(select(Events.additional_details).where(Events.id == registration.event_id))
    out["missing_answers"] = [] if registration.ticket_revoked_at is not None else Form(form).missing(registration.additional_details)
    return out


@router.patch("/{event_id}/info/{registration_id}", summary="Correct a registration")
async def update_event_registration(
    user: ClubAuth,
    event_id: int,
    registration_id: str,
    body: RegistrationUpdateRequest,
    session: SessionDep = SessionDep,
) -> EventRegistrationDetailResponse:
    result = await service.update_registration(
        session,
        user_id=user.id,
        event_id=event_id,
        registration_id=registration_id,
        full_name=body.full_name,
        email=body.email,
        phone=body.phone,
        role=body.role,
        additional_details=body.additional_details,
        as_admin=is_admin_user(user),
    )
    if body.additional_details is not None:
        # Answered for any of their asks with nothing left (app/api/missing_answers).
        from app.api.missing_answers import people, service as missing_answers
        from app.api.missing_answers.models import REGISTRATION

        event = await session.get(Events, result.event_id)
        if event is not None:
            await missing_answers.after_answers_changed(session, event, await people.load_one(session, event, REGISTRATION, result.id))
    return jsonable_encoder(await _with_deliveries(session, result))


@router.delete("/{event_id}/info/{registration_id}", summary="Take someone off the list")
async def remove_event_registration(
    user: ClubAuth,
    event_id: int,
    registration_id: str,
    confirm_slug: str = Query(..., description="The event's slug, typed to confirm"),
    session: SessionDep = SessionDep,
) -> dict:
    await service.remove_registration(
        session, user_id=user.id, event_id=event_id, registration_id=registration_id,
        confirm_slug=confirm_slug, as_admin=is_admin_user(user),
    )
    return {"message": "Removed"}


@router.post("/{event_id}/attendees", summary="Add a guest by hand")
async def add_event_attendee(
    user: ClubAuth,
    event_id: int,
    body: AddAttendeeRequest,
    session: SessionDep = SessionDep,
) -> EventRegistrationDetailResponse:
    """Not the public form: nothing is emailed from here. Send tickets
    delivers theirs, and records it."""
    result = await service.add_attendee(
        session, user_id=user.id, event_id=event_id,
        full_name=body.full_name, email=body.email, phone=body.phone, role=body.role,
        additional_details=body.additional_details, as_admin=is_admin_user(user),
    )
    return jsonable_encoder(await _with_deliveries(session, result))


@router.post("/{event_id}/import", summary="Import a guest list (CSV or Excel)")
async def import_event_registrations(
    user: ClubAuth,
    event_id: int,
    session: SessionDep = SessionDep,
    file: UploadFile = Form(...),
) -> ImportLogSummary:
    """The organiser's import: rows become registrations, nobody is emailed
    from here, and the run is recorded against the event so the panel can
    show what happened to every row."""
    from app.api.events.access import ensure_event_access
    from sqlalchemy.orm import joinedload

    event = await session.scalar(select(Events).filter(Events.id == event_id).options(joinedload(Events.club)))
    if not event:
        raise CustomHTTPException(404, "Event not found")
    ensure_event_access(event, user.id, is_admin_user(user), message="Not authorized to manage this event")
    df = await read_excel(file)
    missing = [c for c in ("full_name", "email") if c not in df.columns]
    if missing:
        raise CustomHTTPException(422, message=f"The file needs a column for {', '.join(missing)}.", errors={"fields": {c: "missing column" for c in missing}})
    background_log = await create_background_task_log(
        session, f"Import {file.filename or 'guest list'} into '{event.name}'", "event_registrations_bulk_import",
    )
    background_log.event_id = event_id
    # The rows run as a job after this answers (service.enqueue_import).
    await service.enqueue_import(session, event_id, df, background_log, False)
    await session.commit()
    return service.summarise_import(background_log)


@router.get("/{event_id}/imports", summary="Every import into this event, newest first")
async def list_event_imports(
    user: ClubAuth,
    event_id: int,
    session: SessionDep = SessionDep,
) -> list[ImportLogSummary]:
    return await service.list_imports(session, user_id=user.id, event_id=event_id, as_admin=is_admin_user(user))


@router.post("/{event_id}/bulk-import", summary="Bulk import user registrations (admin)")
async def bulk_import_event_registrations(
    user: ContentAuth,
    event_id: int,
    session: SessionDep = SessionDep,
    file: UploadFile = Form(...),
) -> BackgroundTaskLogResponseSchema:
    """Writes registrations into any club's event and mails every row its
    ticket, so it is a change to a club's records: MANAGE_CONTENT, the
    capability an admin needs to use a club's own routes to change anything
    (403 INSUFFICIENT_ADMIN_ROLE for a viewer or support admin)."""
    df = await read_excel(file)
    event = await session.scalar(select(Events).filter(Events.id == event_id))
    if not event:
        raise CustomHTTPException(404, "Event not found")
    background_log = await create_background_task_log(
        session,
        f"Bulk Import Event Registrations for '{event.name}'",
        "event_registrations_bulk_import",
    )
    await service.enqueue_import(session, event_id, df, background_log)
    await session.commit()
    return jsonable_encoder(background_log)


from app.api.events.registration.schemas import EventAttendanceUpdate

@router.post("/{event_id}/attendance/{registration_id}", summary="Mark attendance")
async def mark_attendance(
    user: ClubAuth,
    event_id: int,
    registration_id: str,
    attendance: EventAttendanceUpdate,
    background_tasks: BackgroundTasks,
    session: SessionDep = SessionDep,
) -> EventRegistrationDetailResponse:
    result = await service.mark_attendance(
        session,
        user_id=user.id,
        event_id=event_id,
        registration_id=registration_id,
        is_attended=attendance.is_attended,
        as_admin=is_admin_user(user),
        background=background_tasks,
    )
    return jsonable_encoder(result)


# ---------------------------------------------------------------------------
# Winners.
#
# `is_won` and `position` have been columns on every registration since the
# table was written, and the badge checker reads `position` for events_won,
# runner_up_count and podium_count -- but nothing in the API ever wrote
# either, so those three badges could not be earned by anyone.
# ---------------------------------------------------------------------------


@router.get("/{event_id}/winners", summary="List an event's winners")
async def list_event_winners(
    event_id: int,
    user: ClubAuth,
    session: SessionDep,
) -> list[EventRegistrationPublicMin]:
    winners = await service.list_winners(
        session,
        user_id=user.id,
        event_id=event_id,
        as_admin=is_admin_user(user),
    )
    return [
        EventRegistrationPublicMin(
            id=w.id,
            ticket_id=w.ticket_id or "",
            event_id=w.event_id,
            is_paid=w.is_paid,
            full_name=w.full_name or "",
            email=w.email or "",
            phone=w.phone,
            actual_amount=float(w.actual_amount or 0),
            paid_amount=float(w.paid_amount or 0),
            is_attended=w.is_attended,
            is_won=w.is_won,
            position=w.position,
            institution=w.institution,
            name=w.full_name or "",
            created_at=w.created_at,
        )
        for w in winners
    ]


@router.put(
    "/{event_id}/winners/{registration_id}",
    summary="Set or clear a registration's placing",
)
async def set_event_winner(
    event_id: int,
    registration_id: str,
    body: SetWinnerRequest,
    user: ClubAuth,
    session: SessionDep,
) -> EventRegistrationDetailResponse:
    """
    `position: 1` marks first place, `position: null` clears the placing.

    Placings need not be unique within an event -- joint winners are real and
    rejecting them would be a surprise with no upside.
    """
    result = await service.set_winner(
        session,
        user_id=user.id,
        event_id=event_id,
        registration_id=registration_id,
        position=body.position,
        as_admin=is_admin_user(user),
    )
    return jsonable_encoder(result)


# ---------------------------------------------------------------------------
# Roles.
#
# An event can hold a separate ticket or certificate design for speakers and
# staff, but the renderer chooses one by the registration's role -- so until
# something could write it, every variant an organiser designed would sit
# unused while everyone received the event default.
# ---------------------------------------------------------------------------


@router.put(
    "/{event_id}/role/{registration_id}",
    summary="Set or clear which role a registration is attending as",
)
async def set_registration_role(
    event_id: int,
    registration_id: str,
    body: SetRoleRequest,
    user: ClubAuth,
    session: SessionDep,
) -> EventRegistrationDetailResponse:
    """
    `role: "speaker"` marks a speaker, `role: null` resets them to attendee.

    Every registration is an attendee until an organiser says otherwise, so
    there is no "no role" to return to. An attendee receives the event's
    default design anyway unless the club has drawn an attendee variant.
    """
    # CustomBaseModel sets use_enum_values, so an enum-annotated field
    # arrives as a plain string -- the service wants the member.
    role = RegistrationRole(body.role) if body.role else None

    result = await service.set_role(
        session,
        user_id=user.id,
        event_id=event_id,
        registration_id=registration_id,
        role=role,
        as_admin=is_admin_user(user),
    )
    return jsonable_encoder(result)
