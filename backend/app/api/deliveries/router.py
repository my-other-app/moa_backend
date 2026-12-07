"""Sending tickets, and what became of them."""
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Query, Response

from app.api.deliveries import service
from app.api.deliveries.models import DeliveryChannel, DeliveryKind
from app.api.deliveries.schemas import (
    DeliveryChannels,
    DeliveryChannelsState,
    DeliveryLog,
    DeliverySummary,
    RevokeRequest,
    SendOneRequest,
    SendResponse,
    SendTicketsRequest,
    TicketState,
)
from app.core.auth.dependencies import ClubAuth
from app.core.auth.permissions import EXPORT_DATA, ensure_admin_can
from app.db.core import SessionDep

router = APIRouter(prefix="/events/{event_id}")


@router.post("/tickets/send", summary="Email tickets to the guests who have not had theirs")
async def send_tickets(
    session: SessionDep,
    user: ClubAuth,
    event_id: int,
    body: SendTicketsRequest,
) -> SendResponse:
    """Never re-sends a channel already sent unless `only` is `all`. A guest
    with no address on a channel is skipped, not failed. The sending happens
    after this answers; the summary says how it is going."""
    event = await service.event_for_club(session, user, event_id)
    result = await service.queue(
        session,
        event,
        DeliveryKind.ticket,
        registration_ids=body.registration_ids,
        only=body.only,
        force=body.only == "all",
        send=True,
        mode=body.channels,
    )
    return SendResponse(**{k: v for k, v in result.items() if k != "ids"})


@router.post("/tickets/{registration_id}/send", summary="One guest's ticket again")
async def send_one(
    session: SessionDep,
    user: ClubAuth,
    event_id: int,
    registration_id: UUID,
    body: Optional[SendOneRequest] = None,
) -> SendResponse:
    """A guest who lost the email, or a corrected address. Earlier deliveries
    do not stop it. `channels` unset: the event's choice for tickets."""
    event = await service.event_for_club(session, user, event_id)
    result = await service.queue(
        session, event, DeliveryKind.ticket, registration_ids=[registration_id], only="all", force=True, send=True,
        mode=body.channels if body else None,
    )
    return SendResponse(**{k: v for k, v in result.items() if k != "ids"})


@router.post("/tickets/{registration_id}/revoke", summary="Refuse this ticket at the door")
async def revoke(
    session: SessionDep, user: ClubAuth, event_id: int, registration_id: UUID, body: RevokeRequest
) -> TicketState:
    event = await service.event_for_club(session, user, event_id)
    reg = await service.set_revoked(session, event, registration_id, True, body.reason)
    return TicketState(registration_id=reg.id, ticket_id=reg.ticket_id, revoked_at=reg.ticket_revoked_at)


@router.post("/tickets/{registration_id}/reinstate", summary="Accept this ticket again")
async def reinstate(session: SessionDep, user: ClubAuth, event_id: int, registration_id: UUID) -> TicketState:
    event = await service.event_for_club(session, user, event_id)
    reg = await service.set_revoked(session, event, registration_id, False)
    return TicketState(registration_id=reg.id, ticket_id=reg.ticket_id, revoked_at=reg.ticket_revoked_at)


@router.get("/tickets/bundle.zip", summary="Every ticket PDF, one file per guest")
async def bundle(session: SessionDep, user: ClubAuth, event_id: int) -> Response:
    # Every guest's ticket at once: for an admin, a data export.
    ensure_admin_can(user, EXPORT_DATA)
    event = await service.event_for_club(session, user, event_id)
    from fastapi.responses import FileResponse
    from starlette.background import BackgroundTask

    from app.core.utils import csv_export

    path = await service.bundle_zip_file(session, event)
    return FileResponse(
        path, media_type="application/zip", background=BackgroundTask(csv_export.remove, path),
        headers={"Content-Disposition": f'attachment; filename="{event.slug}-tickets.zip"'},
    )


@router.get("/deliveries/summary", summary="How many were reached, per channel")
async def deliveries_summary(
    session: SessionDep, user: ClubAuth, event_id: int, kind: DeliveryKind = Query(DeliveryKind.ticket)
) -> DeliverySummary:
    """Polled every 3 s while anything is still sending: kept 3 s per event
    and kind, and shared by every tab (app/api/hot_reads)."""
    from app.api import hot_reads

    event = await service.event_for_club(session, user, event_id)
    return DeliverySummary(**await hot_reads.kept(
        ("deliveries-summary", event.id, kind.value), hot_reads.DELIVERIES_SECONDS, lambda: service.summary(session, event, kind),
    ))


@router.get("/deliveries", summary="Every send to every guest, newest first")
async def deliveries_log(
    session: SessionDep,
    user: ClubAuth,
    event_id: int,
    kind: Optional[str] = Query(None, pattern="^(ticket|certificate|reminder|message)$"),
    channel: Optional[DeliveryChannel] = Query(None),
    problem: bool = Query(False, description="Only sends that failed or came back"),
    search: Optional[str] = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    order: Optional[str] = Query(None, pattern="^(asc|desc)$", description="unset: newest first"),
    after: Optional[str] = Query(None, max_length=300, description="From `next_after`: the page after that row (page is then ignored)"),
) -> DeliveryLog:
    event = await service.event_for_club(session, user, event_id)
    return DeliveryLog(
        **await service.log(
            session, event, kind=kind, channel=channel, problem=problem, search=search, page=page, page_size=page_size,
            order=order, after=after,
        )
    )


@router.get("/deliveries/export.csv", summary="The delivery log for the filters, every row, as a CSV streamed from the server")
async def deliveries_export(
    session: SessionDep,
    user: ClubAuth,
    event_id: int,
    kind: Optional[str] = Query(None, pattern="^(ticket|certificate|reminder|message)$"),
    channel: Optional[DeliveryChannel] = Query(None),
    problem: bool = Query(False),
    search: Optional[str] = Query(None, max_length=100),
):
    from app.core.utils import csv_export

    ensure_admin_can(user, EXPORT_DATA)
    event = await service.event_for_club(session, user, event_id)
    path = await csv_export.write_csv(
        service.log_export_rows(session, event, kind=kind, channel=channel, problem=problem, search=search),
        headers=service.LOG_EXPORT_HEADERS, prefix="deliveries-",
    )
    return csv_export.csv_response(path, f"deliveries-{event.id}.csv")


async def _channels_state(session, event) -> DeliveryChannelsState:
    note = await service.whatsapp_available(session, event)
    return DeliveryChannelsState(**service.channel_modes(event), whatsapp_available=note is None, whatsapp_note=note)


@router.get("/delivery-channels", summary="How tickets, reminders and certificates reach guests")
async def get_delivery_channels(session: SessionDep, user: ClubAuth, event_id: int) -> DeliveryChannelsState:
    event = await service.event_for_club(session, user, event_id)
    return await _channels_state(session, event)


@router.put("/delivery-channels", summary="Choose email, WhatsApp or both for each automatic send")
async def put_delivery_channels(
    session: SessionDep, user: ClubAuth, event_id: int, body: DeliveryChannels
) -> DeliveryChannelsState:
    """"whatsapp" still emails whoever WhatsApp can't reach (not opted in, no
    number, or the message failed). Applies to sends from now on."""
    event = await service.event_for_club(session, user, event_id)
    event.delivery_channels = body.model_dump()
    await session.commit()
    await session.refresh(event)
    return await _channels_state(session, event)
