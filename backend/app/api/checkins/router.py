"""Doors, the team, the gate and the check-in log."""
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Query, Request, Response
from slowapi.util import get_remote_address

from app.api.checkins import doors as doors_mod
from app.api.checkins import service
from app.api.checkins import test_mode as test_mode_mod
from app.api.checkins.gate_auth import GateAuth, load_event
from app.api.checkins.models import CheckInVia, DoorKind
from app.api.checkins.schemas import (
    ByHandBody,
    CaptureBody,
    CaptureResult,
    CheckInLog,
    DoorCreate,
    DoorOut,
    DoorUpdate,
    GateContext,
    GateSearchRow,
    GateSettings,
    GateSettingsUpdate,
    LinkOut,
    LinkRequest,
    ScanBatchBody,
    ScanBatchResult,
    ScanBody,
    ScanResult,
    TeamOut,
    VolunteerUpdate,
    WalkupBody,
    WalkupResult,
)
from app.api.deliveries import service as deliveries
from app.api.kiosk.schemas import DoorPrintBody, PrintRequestOut
from app.core.auth.permissions import EXPORT_DATA, ensure_admin_can
from app.core.auth.dependencies import ClubAuth
from app.core.rate_limit import limiter
from app.db.core import SessionDep
from app.response import CustomHTTPException

router = APIRouter(prefix="/events/{event_id}")


# --- doors ----------------------------------------------------------------------


@router.get("/door-devices", summary="The phones with the door console open, and the kiosks (batch 13)")
async def door_devices(session: SessionDep, user: ClubAuth, event_id: int) -> dict:
    """{counts: {phones, kiosks, window_seconds, last_seen_at}, items: [{id,
    name, kind: app|web, who, first_seen_at, last_seen_at, active}]}: a
    phone is "on" when its console reached the gate in the last two minutes.
    At most 200 devices, the latest seen first."""
    from app.api.checkins import devices

    event = await deliveries.event_for_club(session, user, event_id)
    return {"counts": await devices.counts(session, event.id), "items": await devices.listing(session, event.id)}


@router.get("/doors", summary="Every door on the event")
async def list_doors(session: SessionDep, user: ClubAuth, event_id: int) -> list[DoorOut]:
    event = await deliveries.event_for_club(session, user, event_id)
    return [DoorOut(**d) for d in await doors_mod.list_doors(session, event)]


@router.post("/doors", summary="A new door")
async def create_door(session: SessionDep, user: ClubAuth, event_id: int, body: DoorCreate) -> DoorOut:
    event = await deliveries.event_for_club(session, user, event_id)
    door = await doors_mod.create_door(session, event, name=body.name, kind=DoorKind(body.kind), purpose=body.purpose)
    return DoorOut(**next(d for d in await doors_mod.list_doors(session, event) if d["id"] == door.id))


@router.patch("/doors/{door_id}", summary="Rename, retire or reorder a door")
async def update_door(session: SessionDep, user: ClubAuth, event_id: int, door_id: UUID, body: DoorUpdate) -> DoorOut:
    event = await deliveries.event_for_club(session, user, event_id)
    await doors_mod.update_door(session, event, door_id, **body.model_dump(exclude_unset=True))
    return DoorOut(**next(d for d in await doors_mod.list_doors(session, event) if d["id"] == door_id))


@router.delete("/doors/{door_id}", summary="Delete a door nobody was admitted at")
async def delete_door(session: SessionDep, user: ClubAuth, event_id: int, door_id: UUID) -> dict:
    event = await deliveries.event_for_club(session, user, event_id)
    await doors_mod.delete_door(session, event, door_id)
    return {"deleted": True}


@router.post("/doors/{door_id}/link", summary="A gate link for this door")
async def issue_link(session: SessionDep, user: ClubAuth, event_id: int, door_id: UUID, body: LinkRequest) -> LinkOut:
    """Shown once. A phone that opens it runs the console on this door; the
    previous link stops working."""
    event = await deliveries.event_for_club(session, user, event_id)
    return LinkOut(**await doors_mod.issue_link(session, event, door_id, can_walkup=body.can_walkup, days=body.days))


@router.delete("/doors/{door_id}/link", summary="Stop the door's gate link working")
async def revoke_link(session: SessionDep, user: ClubAuth, event_id: int, door_id: UUID) -> dict:
    event = await deliveries.event_for_club(session, user, event_id)
    await doors_mod.revoke_link(session, event, door_id)
    return {"revoked": True}


# --- the team ----------------------------------------------------------------------


@router.get("/team", summary="Who runs the door, and what each may do")
async def team(session: SessionDep, user: ClubAuth, event_id: int) -> TeamOut:
    event = await deliveries.event_for_club(session, user, event_id)
    return TeamOut(**await service.team(session, event))


@router.patch("/team/{volunteer_id}", summary="A volunteer's switches and door")
async def update_volunteer(session: SessionDep, user: ClubAuth, event_id: int, volunteer_id: int, body: VolunteerUpdate) -> TeamOut:
    event = await deliveries.event_for_club(session, user, event_id)
    await service.update_volunteer(session, event, volunteer_id, body)
    return TeamOut(**await service.team(session, event))


@router.patch("/gate-settings", summary="How the door behaves")
async def gate_settings(session: SessionDep, user: ClubAuth, event_id: int, body: GateSettingsUpdate) -> GateSettings:
    event = await deliveries.event_for_club(session, user, event_id)
    return GateSettings(**await service.update_gate_settings(session, event, body))


# --- the gate ----------------------------------------------------------------------


def _event(request: Request):
    return request.state.gate_event


@router.get("/gate/context", summary="Everything the console needs on open")
async def gate_context(request: Request, session: SessionDep, actor: GateAuth, event_id: int) -> GateContext:
    return GateContext(**await service.context(session, _event(request), actor))


@router.post("/gate/scan", summary="A ticket at the door. Six outcomes, all 200.")
async def gate_scan(request: Request, session: SessionDep, actor: GateAuth, event_id: int, body: ScanBody, background_tasks: BackgroundTasks) -> ScanResult:
    """The ticket's scan code (or the registration's id). An admission number
    is not a scan code: find the guest by it in the search instead.

    A guest already in answers ALREADY_CHECKED_IN (`again` false,
    `reentries`, `may_let_in_again`). Only an organiser may send it once more
    with `again: true` to let them in again; anyone else gets 403
    ORGANISER_ONLY (batch 21)."""
    if not actor.permissions["check_in"]:
        raise CustomHTTPException(403, message="You may not check guests in at this door.")
    event = _event(request)
    _organiser_for_again(body.again, actor)
    if body.test_mode or test_mode_mod.from_header(request):
        return ScanResult(**await test_mode_mod.scan(session, event, code=body.code, door_label=body.door, client_ref=body.client_ref, scanned_at=body.scanned_at, actor=actor, again=body.again))
    result = await service.scan(session, event, code=body.code, door_label=body.door, client_ref=body.client_ref, scanned_at=body.scanned_at, actor=actor, via=CheckInVia.gate, background=background_tasks, again=body.again)
    if request.headers.get(APP_VERSION_HEADER) and result.get("outcome") == "CHECKED_IN" and not result.get("again"):
        await _app_card(session, event, body.code, body.door, actor)
    return ScanResult(**result)


def _organiser_for_again(again: bool, actor) -> None:
    """Batch 21 (owner, 11 Dec): only an organiser lets a guest who is already in through again."""
    if again and not actor.may_let_in_again:
        raise CustomHTTPException(403, message=service.ORGANISER_ONLY_MESSAGE, error_code=service.ORGANISER_ONLY)


#: The MyOtherApp phone app sends its version on every request; the web door console does not.
APP_VERSION_HEADER = "X-App-Version"


async def _app_card(session, event, code: str, door_name: Optional[str], actor) -> None:
    """The phone app's door console admits but never asks for the card the
    way the web console does after its scan. With "Print the card when a
    guest is checked in" on, ask for it here, at the console's door (so a
    desk's own printer takes it). Best effort: the check-in is already saved,
    and a card that cannot be queued is logged, never an error."""
    if not getattr(event, "auto_print_badges", False):
        return
    import logging

    from sqlalchemy import func, select

    from app.api.checkins.models import Doors
    from app.api.events.models import EventRegistrationsLink as R
    from app.api.kiosk import print_requests

    try:
        reg = await session.scalar(select(R).where(R.event_id == event.id, R.ticket_id == (code or "").strip().upper(), R.is_deleted == False))  # noqa: E712
        if reg is None or getattr(reg, "badge_printed_at", None) is not None:
            return
        door_id = getattr(getattr(actor, "door", None), "id", None)
        if door_id is None and door_name:
            door_id = await session.scalar(select(Doors.id).where(Doors.event_id == event.id, func.lower(Doors.name) == door_name.strip().lower()))
        await print_requests.ask(session, event, reg, source="door", user_id=actor.user_id, door_id=door_id, override=False, by_organiser=bool(actor.full))
    except Exception:  # noqa: BLE001 - printing is best effort after the check-in
        logging.getLogger(__name__).warning("could not queue the card after an app door scan", exc_info=True)
        await session.rollback()


@router.post("/gate/scan-batch", summary="The offline queue, drained")
async def gate_scan_batch(request: Request, session: SessionDep, actor: GateAuth, event_id: int, body: ScanBatchBody, background_tasks: BackgroundTasks) -> ScanBatchResult:
    if not actor.permissions["check_in"]:
        raise CustomHTTPException(403, message="You may not check guests in at this door.")
    scans = [s.model_dump() for s in body.scans]
    if test_mode_mod.from_header(request):
        for s in scans:
            s["test_mode"] = True
    return ScanBatchResult(results=await service.scan_batch(session, _event(request), scans, actor, background=background_tasks))


def _gate_caller(request: Request) -> str:
    """The gate's limits are per door link or per account (gate_auth.actor_key)."""
    return getattr(request.state, "gate_actor_key", None) or get_remote_address(request)


#: Searches a door link or an account may make: plenty for a busy door, few
#: for walking the list a name at a time.
GATE_SEARCH_LIMIT = "90/minute"


@router.get("/gate/search", summary="Find a guest by name, email or ticket")
@limiter.limit(GATE_SEARCH_LIMIT, key_func=_gate_caller)
async def gate_search(request: Request, session: SessionDep, actor: GateAuth, event_id: int, q: str = Query("", max_length=100)) -> list[GateSearchRow]:
    """Three characters at least (an admission number typed whole: any).
    Door staff -- a gate link, a volunteer, a member with the Door role --
    get the rows with contacts and ticket ids masked (club_access.door), and
    an email or ticket id matches for them only typed whole."""
    from app.api.club_access import door

    if not actor.permissions["check_in"]:
        raise CustomHTTPException(403, message="You may not check guests in at this door.")
    rows = await service.search(session, _event(request), q, whole_codes=door.viewing(request.scope.get("state")))
    return [GateSearchRow(**r) for r in rows]


@router.post("/gate/check-in/{registration_id}", summary="Check a guest in by hand")
async def gate_check_in(request: Request, session: SessionDep, actor: GateAuth, event_id: int, registration_id: UUID, body: ByHandBody, background_tasks: BackgroundTasks) -> ScanResult:
    """A dead phone, a ticket left at home, a name read off a list."""
    if not actor.permissions["check_in"]:
        raise CustomHTTPException(403, message="You may not check guests in at this door.")
    _organiser_for_again(body.again, actor)
    if body.test_mode or test_mode_mod.from_header(request):
        event = _event(request)
        reg = await service.registration_of(session, event, registration_id)
        return ScanResult(**await test_mode_mod.scan(session, event, registration=reg, door_label=body.door or "Desk", client_ref=body.client_ref or f"hand-{uuid4().hex}", scanned_at=None, actor=actor, via=CheckInVia.desk, again=body.again))
    return ScanResult(**await service.check_in_by_hand(session, _event(request), registration_id, body.door, actor, background=background_tasks, again=body.again, client_ref=body.client_ref))


@router.post("/gate/print-request/{registration_id}", summary="Send a guest's card to a print station", status_code=201)
async def gate_print_request(request: Request, session: SessionDep, actor: GateAuth, event_id: int, registration_id: UUID, body: DoorPrintBody, response: Response) -> PrintRequestOut:
    """Who may print a card at the door today may queue it: the club, a
    volunteer, a door's gate link. Only the club may override the reprint rule."""
    from app.api.kiosk import print_requests

    event = _event(request)
    reg = await print_requests.registration_in(session, event, registration_id)
    # The card prints at this door's station: a gate link's own door, else
    # the door the console says it runs at (by id, or by its typed name).
    door = actor.door
    if door is None and body.door_id is not None:
        door = await doors_mod.door_of(session, event, body.door_id)
    elif door is None and body.door:
        door = await doors_mod.by_name(session, event.id, doors_mod.normalize(body.door))
    out, created = await print_requests.ask(
        session, event, reg, source="door", user_id=actor.user_id, door_id=door.id if door is not None else None, override=body.override and actor.full, by_organiser=actor.full,
    )
    response.status_code = 201 if created else 200
    return PrintRequestOut(**out)


@router.delete("/gate/check-in/{registration_id}", summary="Take a check-in back")
async def gate_undo(request: Request, session: SessionDep, actor: GateAuth, event_id: int, registration_id: UUID) -> dict:
    """For the one it landed on by mistake. The club only: a volunteer's door
    has a scan behind it and offers nothing like this."""
    if not actor.full:
        raise CustomHTTPException(403, message="Only the organiser can undo a check-in.")
    return await service.undo(session, _event(request), registration_id, actor)


@router.post("/gate/walkup", summary="Register someone at the door and check them in")
async def gate_walkup(request: Request, session: SessionDep, actor: GateAuth, event_id: int, body: WalkupBody, background_tasks: BackgroundTasks) -> WalkupResult:
    if not actor.permissions["walkup"]:
        raise CustomHTTPException(403, message="Walk-ups are not switched on for this door.")
    return WalkupResult(**await service.walkup(session, _event(request), body, actor, background_tasks))


@router.post("/gate/capture/{registration_id}", summary="A phone number asked for at the door")
async def gate_capture(request: Request, session: SessionDep, actor: GateAuth, event_id: int, registration_id: UUID, body: CaptureBody) -> CaptureResult:
    """Part of checking a guest in: a door that may not check guests in may
    not write their number either."""
    if not actor.permissions["check_in"]:
        raise CustomHTTPException(403, message="You may not check guests in at this door.")
    return CaptureResult(**await service.capture_contact(session, _event(request), registration_id, body.phone))


# --- the log ----------------------------------------------------------------------


@router.get("/check-ins", summary="Every admission: where, how, by whom")
async def check_in_log(
    session: SessionDep, user: ClubAuth, event_id: int,
    q: Optional[str] = Query(None, max_length=100), door_id: Optional[UUID] = Query(None), via: Optional[str] = Query(None, pattern="^(gate|kiosk|walkup|offline_sync|desk|phone|app)$"),
    by: Optional[int] = Query(None), order: str = Query("newest", pattern="^(newest|oldest)$"), page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
) -> CheckInLog:
    event = await deliveries.event_for_club(session, user, event_id)
    return CheckInLog(**await service.log(session, event, q=q, door_id=door_id, via=via, by=by, order=order, page=page, page_size=page_size))


@router.get("/check-ins/export.csv", summary="Every admission for the filters, as a CSV streamed from the server")
async def check_in_export(
    session: SessionDep, user: ClubAuth, event_id: int,
    q: Optional[str] = Query(None, max_length=100), door_id: Optional[UUID] = Query(None), via: Optional[str] = Query(None, pattern="^(gate|kiosk|walkup|offline_sync|desk|phone|app)$"),
    by: Optional[int] = Query(None), order: str = Query("newest", pattern="^(newest|oldest)$"),
):
    from app.core.utils import csv_export

    ensure_admin_can(user, EXPORT_DATA)
    event = await deliveries.event_for_club(session, user, event_id)
    path = await csv_export.write_csv(
        service.log_export_rows(session, event, q=q, door_id=door_id, via=via, by=by, order=order),
        headers=service.LOG_EXPORT_HEADERS, prefix="checkins-",
    )
    return csv_export.csv_response(path, f"check-ins-{event.id}.csv", cache_control="no-store")
