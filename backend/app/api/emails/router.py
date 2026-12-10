"""Designed emails for an event, the club's library of them, every message
sent, and the public file links those emails carry."""
import asyncio
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Body, File, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse

from app.api.deliveries import service as deliveries
from app.api.emails import figures, library_overview, old_links, review, service
from app.api.emails.models import EmailStage
from app.api.emails.schemas import (
    LibraryOverview,
    AfterEventOut,
    AudienceCount,
    AudienceRequest,
    EmailContext,
    EmailTemplateCreate,
    EmailTemplateOut,
    ImageUpload,
    MessageCreate,
    MessageDetail,
    MessageOut,
    MessagePage,
    PreviewRequest,
    PreviewResponse,
    ReviewEmailOut,
    ReviewResendCount,
    ReviewResendOut,
    ReviewResendRequest,
    TemplateSendRequest,
    TemplatesOut,
    TestSendRequest,
    TestSendResponse,
)
from app.api.events.certificates import availability, certificate_document, certificate_style
from app.api.events.models import EventRegistrationsLink, Events
from app.api.events.tickets import ticket_document, ticket_style
from app.core.auth.dependencies import ClubAuth
from app.core.mail import links
from app.core.mail.schema import EmailTemplateFields
from app.core.storage.images import store_image
from app.db.core import SessionDep
from app.response import CustomHTTPException
from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload

router = APIRouter(prefix="/events/{event_id}/emails")
messages_router = APIRouter(prefix="/events/{event_id}/messages")
library_router = APIRouter(prefix="/clubs/me/emails")
public_router = APIRouter(prefix="/files")

EMAIL_IMAGE_WIDTH = 1200


def _templates_out(data: dict) -> TemplatesOut:
    return TemplatesOut(
        journey=[{**s, "template": service.template_out(s["template"]), "last_message": service.message_out(s["last_message"]) if s["last_message"] else None} for s in data["journey"]],
        custom=[service.template_out(t) for t in data["custom"]],
    )


# --- an event's emails ------------------------------------------------------------


@router.get("", summary="The event's journey emails and custom ones")
async def list_templates(session: SessionDep, user: ClubAuth, event_id: int) -> TemplatesOut:
    event = await deliveries.event_for_club(session, user, event_id)
    return _templates_out(await service.journey(session, event))


@router.get("/context", summary="What the editor needs: tokens, samples, brand")
async def context(session: SessionDep, user: ClubAuth, event_id: int) -> EmailContext:
    event = await deliveries.event_for_club(session, user, event_id)
    return EmailContext(**service.context(event, brand=await service.brand_primary(session, event)))


@router.post("", summary="A new custom email for this event")
async def create_template(session: SessionDep, user: ClubAuth, event_id: int, body: EmailTemplateCreate) -> EmailTemplateOut:
    event = await deliveries.event_for_club(session, user, event_id)
    fields = EmailTemplateFields.model_validate(body.model_dump(by_alias=True, exclude={"stage"}))
    tpl = await service.create_template(session, club_id=event.club_id, event_id=event.id, fields=fields, stage=EmailStage(body.stage), created_by=user.id)
    return EmailTemplateOut(**service.template_out(tpl))


@router.post("/preview", summary="The email as a guest would see it")
async def preview(session: SessionDep, user: ClubAuth, event_id: int, body: PreviewRequest) -> PreviewResponse:
    event = await deliveries.event_for_club(session, user, event_id)
    return PreviewResponse(**await service.preview(session, event, body.subject, body.design, registration_id=body.registration_id))


@router.post("/test", summary="Send this design to one address")
async def send_test(session: SessionDep, user: ClubAuth, event_id: int, body: TestSendRequest) -> TestSendResponse:
    event = await deliveries.event_for_club(session, user, event_id)
    return TestSendResponse(**await service.send_test(session, event, to=str(body.to), subject=body.subject, design=body.design, attachments=body.attachments, registration_id=body.registration_id))


@router.post("/audience", summary="How many guests an audience reaches")
async def audience(session: SessionDep, user: ClubAuth, event_id: int, body: AudienceRequest) -> AudienceCount:
    event = await deliveries.event_for_club(session, user, event_id)
    from app.api.emails import whatsapp_channel
    from app.core import whatsapp

    return AudienceCount(**await service.audience_count(session, event, body), whatsapp=await whatsapp_channel.reach(session, event, body),
                         whatsapp_available=whatsapp.configured())


@router.post("/images", summary="A picture for an email")
async def upload_image(session: SessionDep, user: ClubAuth, event_id: int, file: UploadFile = File(...)) -> ImageUpload:
    event = await deliveries.event_for_club(session, user, event_id)
    # Decoding, shrinking and the S3 upload block: off the event loop.
    raw = await file.read()
    return ImageUpload(**await asyncio.to_thread(store_image, raw, service.image_prefix(event_id=event.id), max_width=EMAIL_IMAGE_WIDTH, name="email"))


# --- an event's registration review emails (app/api/emails/review.py) ------------
#
# Before /{template_id}: "review" is no template's id.


def _actor_name(request: Request, user) -> Optional[str]:
    """Who pressed it, as the dashboard names them: a team member's own name."""
    from app.api.club_access import service as club_access

    member = club_access.current_member(request)
    if member is not None:
        return member.full_name or member.email or "A team member"
    return getattr(user, "full_name", None) or None


@router.get("/review", summary="The event's registration review emails: whose words, who a resend reaches, the last one")
async def review_emails(session: SessionDep, user: ClubAuth, event_id: int) -> list[ReviewEmailOut]:
    """The six, in the library's order. `source` says whose words the event
    sends: its own copy (`event`), the club's (`club`), or the club's still
    in MyOtherApp's words (`default`). `eligible` is how many people a resend
    would reach now (0 for one that is never sent again: `resendable` false)."""
    event = await deliveries.event_for_club(session, user, event_id)
    out = [ReviewEmailOut(**row) for row in await review.overview(session, event)]
    # The club's library emails made just now are kept, so their ids open.
    await session.commit()
    return out


@router.get("/review/resends", summary="Every time a review email was sent again, newest first")
async def review_resends(session: SessionDep, user: ClubAuth, event_id: int) -> list[ReviewResendOut]:
    event = await deliveries.event_for_club(session, user, event_id)
    return [ReviewResendOut(**review.resend_out(r)) for r in await review.list_resends(session, event)]


@router.put("/review/{stage}", summary="This event's own words for a review email")
async def save_review_email(session: SessionDep, user: ClubAuth, event_id: int, stage: str, body: EmailTemplateFields) -> EmailTemplateOut:
    """The first save makes the event's copy; later ones change it (its
    version climbs when the words do). Words only: always on, no timer, no
    audience; the ticket goes with the ticket email alone."""
    event = await deliveries.event_for_club(session, user, event_id)
    tpl = await review.save(session, event, review.stage_of(stage), body, created_by=user.id)
    return EmailTemplateOut(**service.template_out(tpl))


@router.delete("/review/{stage}", summary="Back to the club's words for a review email")
async def drop_review_email(session: SessionDep, user: ClubAuth, event_id: int, stage: str) -> EmailTemplateOut:
    """Drops the event's copy and answers the email the event sends now (the
    club's, or MyOtherApp's). No copy: nothing to drop, the same answer."""
    event = await deliveries.event_for_club(session, user, event_id)
    _source, tpl = await review.drop(session, event, review.stage_of(stage))
    return EmailTemplateOut(**service.template_out(tpl))


@router.post("/review/{stage}/resend/count", summary="How many people a resend would reach now")
async def count_review_resend(session: SessionDep, user: ClubAuth, event_id: int, stage: str) -> ReviewResendCount:
    event = await deliveries.event_for_club(session, user, event_id)
    return ReviewResendCount(**await review.count(session, event, review.stage_of(stage)))


@router.post("/review/{stage}/resend", summary="Send the email's current words to the people it already went to")
async def resend_review_email(
    request: Request, session: SessionDep, user: ClubAuth, event_id: int, stage: str, body: ReviewResendRequest,
) -> ReviewResendOut:
    """Each person once, by email only, counted against the club's emails as
    a message to the guests is. Who it reaches is checked again for each
    person as their copy goes: anyone whose registration moved on is skipped.
    The same `clientRef` again answers the same resend and mails nobody.
    422 `NOT_RESENDABLE` (an email that goes once by itself), `NOT_REVIEWED`
    (the event doesn't review registrations), `NOBODY` (nobody to send to);
    402 `MESSAGE_QUOTA_EXCEEDED` when the club's emails left this month
    (plan and credits) can't cover everyone, with `errors: {needed, available}`."""
    event = await deliveries.event_for_club(session, user, event_id)
    resend = await review.start(
        session, event, review.stage_of(stage), client_ref=body.client_ref, created_by=user.id, created_by_name=_actor_name(request, user),
    )
    return ReviewResendOut(**review.resend_out(resend))


@router.get("/{template_id}", summary="One email")
async def get_template(session: SessionDep, user: ClubAuth, event_id: int, template_id: UUID) -> EmailTemplateOut:
    event = await deliveries.event_for_club(session, user, event_id)
    return EmailTemplateOut(**service.template_out(await service.template_of(session, template_id, event=event)))


@router.put("/{template_id}", summary="Save an email")
async def update_template(session: SessionDep, user: ClubAuth, event_id: int, template_id: UUID, body: EmailTemplateFields) -> EmailTemplateOut:
    event = await deliveries.event_for_club(session, user, event_id)
    tpl = await service.template_of(session, template_id, event=event)
    return EmailTemplateOut(**service.template_out(await service.update_template(session, tpl, body)))


@router.delete("/{template_id}", summary="Delete a custom email")
async def delete_template(session: SessionDep, user: ClubAuth, event_id: int, template_id: UUID) -> dict:
    event = await deliveries.event_for_club(session, user, event_id)
    await service.remove_template(session, await service.template_of(session, template_id, event=event))
    return {"deleted": True}


@router.post("/{template_id}/duplicate", summary="A copy, as a custom email")
async def duplicate_template(session: SessionDep, user: ClubAuth, event_id: int, template_id: UUID) -> EmailTemplateOut:
    event = await deliveries.event_for_club(session, user, event_id)
    tpl = await service.template_of(session, template_id, event=event)
    return EmailTemplateOut(**service.template_out(await service.duplicate_template(session, tpl, created_by=user.id)))


@router.post("/{template_id}/save-to-library", summary="Make this the club's default for the stage")
async def save_to_library(session: SessionDep, user: ClubAuth, event_id: int, template_id: UUID) -> EmailTemplateOut:
    event = await deliveries.event_for_club(session, user, event_id)
    tpl = await service.template_of(session, template_id, event=event)
    # A co-host saves it to its own club's library, not the host's (app/api/cohosts).
    from app.api.cohosts import access as cohosts

    own = cohosts.own_club_id(event, user)
    return EmailTemplateOut(**service.template_out(await service.save_to_library(session, tpl, club_id=own)))


@router.post("/{template_id}/reset", summary="Back to the club's version of this email")
async def reset_template(session: SessionDep, user: ClubAuth, event_id: int, template_id: UUID) -> EmailTemplateOut:
    event = await deliveries.event_for_club(session, user, event_id)
    tpl = await service.template_of(session, template_id, event=event)
    return EmailTemplateOut(**service.template_out(await service.reset_template(session, tpl)))


@router.post("/{template_id}/send", summary="Send this email to its audience now")
async def send_template(
    session: SessionDep, user: ClubAuth, event_id: int, template_id: UUID,
    body: Optional[TemplateSendRequest] = Body(None),
) -> MessageOut:
    """The design is frozen into a message; sending happens after this
    answers. The message's counts say how it went. A `clientRef` the event
    has seen answers with that message and sends nothing again; without one,
    a second click while the first send is still going does the same."""
    event = await deliveries.event_for_club(session, user, event_id)
    tpl = await service.template_of(session, template_id, event=event)
    msg = await service.send_template(session, event, tpl, created_by=user.id, client_ref=body.client_ref if body else None)
    return MessageOut(**service.message_out(msg, user.full_name))


# --- messages -----------------------------------------------------------------------


@messages_router.get("", summary="Every message sent to this event's guests")
async def list_messages(
    session: SessionDep, user: ClubAuth, event_id: int, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    order: Optional[str] = Query(None, pattern="^(asc|desc)$", description="unset: newest first"),
    kind: Optional[str] = Query(None, pattern="^(BROADCAST|TEMPLATE)$", description="Only this kind (test sends are never listed)"),
) -> MessagePage:
    event = await deliveries.event_for_club(session, user, event_id)
    data = await service.list_messages(session, event, page=page, page_size=page_size, order=order, kind=kind)
    outcomes = await service.outcome_counts(session, [m.id for m in data["items"]])
    meta = await figures.message_meta(session, data["items"])
    from app.api.emails import whatsapp_channel

    # Batch 21 (G79): the WhatsApp copies of the messages sent with them, one grouped read.
    wa = await whatsapp_channel.counts(session, event.id, [m.id for m in data["items"] if "whatsapp" in (m.channels or [])])
    items = []
    for m in data["items"]:
        out = service.message_out(m)
        out["delivered_count"], out["bounced_count"] = outcomes.get(m.id, (0, 0))
        out["stage"], out["trigger_mode"] = meta.get(m.id, (None, None))
        if "whatsapp" in (m.channels or []):
            out["whatsapp"] = wa.get(m.id, {"sent": 0, "failed": 0, "skipped": 0})
        items.append(out)
    return MessagePage(
        items=items, total=data["total"], page=data["page"], page_size=data["page_size"],
        summary=await figures.event_summary(session, event),
        # The month of the club signed in: a co-host sees its own, never the host's.
        this_month=await figures.club_month(session, _viewer_club_id(user, event)),
    )


def _viewer_club_id(user, event) -> Optional[int]:
    from app.api.cohosts.access import _club_of

    club = _club_of(user)
    return club.id if club is not None else event.club_id


@messages_router.get("/after", summary="After the event: drafts, feedback replies, the recommend score, unsubscribes")
async def after_event(session: SessionDep, user: ClubAuth, event_id: int) -> AfterEventOut:
    event = await deliveries.event_for_club(session, user, event_id)
    return AfterEventOut(**await figures.after_event(session, event))


@messages_router.post("", summary="Email the guests something now")
async def create_message(session: SessionDep, user: ClubAuth, event_id: int, body: MessageCreate) -> MessageOut:
    event = await deliveries.event_for_club(session, user, event_id)
    if body.client_ref is not None:
        # The composer's second click: the first send is the answer.
        earlier = await service.existing_message(session, event, body.client_ref)
        if earlier is not None:
            return MessageOut(**service.message_out(earlier, user.full_name))
    from app.api.emails import whatsapp_channel
    from app.core import whatsapp

    channels = whatsapp_channel.clean(body.channels)
    if whatsapp_channel.WHATSAPP in channels:
        if not whatsapp.configured():
            raise CustomHTTPException(422, message="WhatsApp isn't set up for messages yet. Send it by email.", error_code="WHATSAPP_NOT_SET_UP")
        if body.audience.who == "WAITING_FOR_REVIEW":
            raise CustomHTTPException(422, message="People waiting for review get this by email only.", error_code="WHATSAPP_NOT_FOR_REQUESTS")
    msg = await service.send_broadcast(
        session, event, subject=body.subject, body=body.body, design=body.design, attachments=body.attachments, audience=body.audience,
        client_ref=body.client_ref, created_by=user.id,
    )
    if whatsapp_channel.WHATSAPP in channels:
        # Batch 21 (G79): the WhatsApp copy, from a job after the commit.
        msg.channels = channels
        await whatsapp_channel.enqueue(session, msg, body.audience)
        await session.commit()
    return MessageOut(**service.message_out(msg, user.full_name))


@messages_router.get("/{message_id}", summary="One message and who it reached")
async def get_message(
    session: SessionDep, user: ClubAuth, event_id: int, message_id: UUID,
    problem: bool = False, search: Optional[str] = None, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
) -> MessageDetail:
    event = await deliveries.event_for_club(session, user, event_id)
    msg = await service.message_of(session, event, message_id)
    data = await service.message_deliveries(session, msg, problem=problem, search=search, page=page, page_size=page_size)
    out = service.message_out(msg)
    out["stage"], out["trigger_mode"] = (await figures.message_meta(session, [msg])).get(msg.id, (None, None))
    return MessageDetail(message=out, **data)


# --- the club's library --------------------------------------------------------------


@library_router.get("", summary="The club's email library")
async def list_library(session: SessionDep, user: ClubAuth) -> list[EmailTemplateOut]:
    club = await service.club_of(session, user)
    library = await service.ensure_library(session, club.id)
    # The emails made just now are kept, so the ids answered here can be opened.
    await session.commit()
    return [EmailTemplateOut(**service.template_out(t)) for t in library]


@library_router.post("", summary="A new custom email in the library")
async def create_library_template(session: SessionDep, user: ClubAuth, body: EmailTemplateCreate) -> EmailTemplateOut:
    club = await service.club_of(session, user)
    fields = EmailTemplateFields.model_validate(body.model_dump(by_alias=True, exclude={"stage"}))
    tpl = await service.create_template(session, club_id=club.id, event_id=None, fields=fields, stage=EmailStage(body.stage), created_by=user.id)
    return EmailTemplateOut(**service.template_out(tpl))


@library_router.post("/preview", summary="A library email with sample values")
async def preview_library(session: SessionDep, user: ClubAuth, body: PreviewRequest) -> PreviewResponse:
    club = await service.club_of(session, user)
    return PreviewResponse(**await service.preview(session, service.sample_event(club), body.subject, body.design, club_id=club.id))


@library_router.get("/context", summary="What the library editor needs")
async def library_context(session: SessionDep, user: ClubAuth) -> EmailContext:
    club = await service.club_of(session, user)
    return EmailContext(**service.context(service.sample_event(club), brand="#1db9a0"))


@library_router.post("/images", summary="A picture for a library email")
async def upload_library_image(session: SessionDep, user: ClubAuth, file: UploadFile = File(...)) -> ImageUpload:
    club = await service.club_of(session, user)
    raw = await file.read()
    return ImageUpload(**await asyncio.to_thread(store_image, raw, service.image_prefix(club_id=club.id), max_width=EMAIL_IMAGE_WIDTH, name="email"))


@library_router.get("/overview", summary="The library with how each email is used and what it did, the month in figures, and what goes out next")
async def library_overview_endpoint(session: SessionDep, user: ClubAuth) -> LibraryOverview:
    club = await service.club_of(session, user)
    out = LibraryOverview(**await library_overview.overview(session, club))
    # The library's emails made just now are kept, so their Edit links open.
    await session.commit()
    return out


@library_router.get("/{template_id}", summary="One library email")
async def get_library_template(session: SessionDep, user: ClubAuth, template_id: UUID) -> EmailTemplateOut:
    club = await service.club_of(session, user)
    return EmailTemplateOut(**service.template_out(await service.template_of(session, template_id, club_id=club.id)))


@library_router.put("/{template_id}", summary="Save a library email")
async def update_library_template(session: SessionDep, user: ClubAuth, template_id: UUID, body: EmailTemplateFields) -> EmailTemplateOut:
    club = await service.club_of(session, user)
    tpl = await service.template_of(session, template_id, club_id=club.id)
    return EmailTemplateOut(**service.template_out(await service.update_template(session, tpl, body)))


@library_router.delete("/{template_id}", summary="Delete a custom library email")
async def delete_library_template(session: SessionDep, user: ClubAuth, template_id: UUID) -> dict:
    club = await service.club_of(session, user)
    await service.remove_template(session, await service.template_of(session, template_id, club_id=club.id))
    return {"deleted": True}


@library_router.post("/{template_id}/reset", summary="Back to MyOtherApp's default for this email")
async def reset_library_template(session: SessionDep, user: ClubAuth, template_id: UUID) -> EmailTemplateOut:
    """A journey or registration review email of the library goes back to
    the words MyOtherApp wrote (its version climbs). 422 for a custom email,
    which has no default."""
    club = await service.club_of(session, user)
    tpl = await service.template_of(session, template_id, club_id=club.id)
    return EmailTemplateOut(**service.template_out(await service.reset_template(session, tpl)))


@library_router.post("/{template_id}/duplicate", summary="A copy in the library")
async def duplicate_library_template(session: SessionDep, user: ClubAuth, template_id: UUID) -> EmailTemplateOut:
    club = await service.club_of(session, user)
    tpl = await service.template_of(session, template_id, club_id=club.id)
    return EmailTemplateOut(**service.template_out(await service.duplicate_template(session, tpl, created_by=user.id)))


# --- files a guest opens from an email ---------------------------------------------------
#
# The JSON errors are what they always were (403 a bad signature, 404 no such
# ticket, 410 revoked or not available). A browser following the link gets
# the same status with a page instead (app/api/emails/old_links.py): what to
# do now, and a form for a fresh link (POST /files/resend).


async def _registration_by_ticket(session, ticket_id: str) -> Optional[EventRegistrationsLink]:
    return await session.scalar(
        select(EventRegistrationsLink)
        .options(joinedload(EventRegistrationsLink.event).joinedload(Events.club), joinedload(EventRegistrationsLink.event).selectinload(Events.cohost_clubs), joinedload(EventRegistrationsLink.user))
        .where(EventRegistrationsLink.ticket_id == ticket_id, EventRegistrationsLink.is_deleted == False)
    )


async def _registration_by_certificate(session, public_id: str) -> Optional[EventRegistrationsLink]:
    from app.core.utils.keys import CERTIFICATE_PUBLIC_ID

    if not CERTIFICATE_PUBLIC_ID.match(public_id or ""):
        return None
    return await session.scalar(
        select(EventRegistrationsLink)
        .options(joinedload(EventRegistrationsLink.event).joinedload(Events.club), joinedload(EventRegistrationsLink.event).selectinload(Events.cohost_clubs), joinedload(EventRegistrationsLink.user))
        .where(EventRegistrationsLink.certificate_public_id == public_id, EventRegistrationsLink.is_deleted == False)  # noqa: E712
    )


def _refused(request: Request, kind: str, ticket_id: str, status: int, message: str, reason: str) -> Response:
    """The JSON error an app has always had, or for a browser the page."""
    if not old_links.wants_html(request):
        raise CustomHTTPException(status, message=message)
    return old_links.page(reason=reason, kind=kind, code=ticket_id[: old_links.CODE_MAX], action=old_links.resend_action(request), status=status)


@public_router.get("/tickets/{ticket_id}.pdf", summary="A guest's ticket, from the link in their email")
async def ticket_file(request: Request, session: SessionDep, ticket_id: str, s: str = Query("")) -> Response:
    if not links.file_token_ok("ticket", ticket_id, s):
        return _refused(request, "ticket", ticket_id, 403, "This link is not valid.", "invalid")
    reg = await _registration_by_ticket(session, ticket_id)
    if reg is None:
        return _refused(request, "ticket", ticket_id, 404, "No such ticket", "invalid")
    if reg.ticket_revoked_at is not None:
        return _refused(request, "ticket", ticket_id, 410, "This ticket has been revoked.", "revoked")
    style = await ticket_style(session, reg)
    # Read: no connection held while it is drawn (or waits for its render).
    await session.commit()
    doc = await ticket_document(session, reg, style)
    return Response(content=doc.content, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{doc.filename}"'})


@public_router.get("/certificates/{public_id}.pdf", summary="A guest's certificate, from the link in their email")
async def certificate_file(request: Request, session: SessionDep, public_id: str, s: str = Query("")) -> Response:
    """By the certificate's own public id (certificate_public_id), signed.
    A link from before, with the ticket id in its place, finds nothing: a
    certificate's address must not carry the code the door scans. Its page
    asks for a fresh link (POST /files/resend), which goes to the address
    the guest registered with."""
    if not links.file_token_ok("certificate", public_id, s):
        return _refused(request, "certificate", public_id, 403, "This link is not valid.", "invalid")
    reg = await _registration_by_certificate(session, public_id)
    if reg is None:
        return _refused(request, "certificate", public_id, 404, "No such certificate", "invalid")
    held = availability(reg)
    if held.reason == "feedback_needed":
        return _refused(request, "certificate", public_id, 403, "Send your feedback for this event to unlock your certificate.",
                        "feedback_needed")
    if not held.available:
        return _refused(request, "certificate", public_id, 410, "This certificate is not available.", "unavailable")
    style = await certificate_style(session, reg)
    await session.commit()
    doc = await certificate_document(session, reg, style)
    return Response(content=doc.content, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{doc.filename}"'})


async def _resend_fields(request: Request) -> dict:
    """kind, code and email from the page's form, or from JSON."""
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    try:
        if ctype == "application/json":
            data = await request.json()
        elif ctype in ("application/x-www-form-urlencoded", "multipart/form-data"):
            data = dict(await request.form())
        else:
            data = {}
    except Exception:  # noqa: BLE001 - a body that does not parse asks for nothing
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {k: (data.get(k) if isinstance(data.get(k), str) else "") for k in ("kind", "code", "email")}


def _looks_like_email(email: str) -> bool:
    local, at, domain = email.rpartition("@")
    return bool(at and local and "." in domain and len(email) <= old_links.EMAIL_MAX and not any(c.isspace() for c in email))


@public_router.post("/resend", summary="A fresh ticket or certificate link, sent to the address the guest registered with")
async def resend_file_link(request: Request, session: SessionDep) -> Response:
    """
    For an emailed link that no longer works. Takes `kind` (`ticket` or
    `certificate`), `code` (the ticket code from the old link) and `email`,
    as a form (the page's) or JSON.

    Always 200 `{"message": "If that email has a ticket for this event,
    we've sent a fresh link."}`, whatever matched: nothing here says whether
    a ticket or an address exists. When the code and the address are a live
    registration's, its ticket (or certificate) email goes again to that
    registration's own address, through the delivery queue, at most once in
    ten minutes. 429 RATE_LIMITED past five tries a minute or twenty an hour
    from one address, or three an hour for one code; 422 when a field is
    missing or malformed. A browser gets each of these as a page.
    """
    as_page = old_links.wants_html(request)
    fields = await _resend_fields(request)
    kind = fields["kind"].strip().lower() or "ticket"
    code, email = fields["code"].strip(), fields["email"].strip()
    shown_kind = kind if kind in links.FILE_KINDS else "ticket"
    action = request.url.path

    if old_links.over_limit(request, code[: old_links.CODE_MAX]):
        if as_page:
            return old_links.page(reason="limited", kind=shown_kind, code=code[: old_links.CODE_MAX], action=action, status=429)
        raise CustomHTTPException(429, message="Too many tries in a short time. Wait a while and try again.", error_code="RATE_LIMITED")
    problem = None
    if kind not in links.FILE_KINDS:
        problem = "That is not a ticket or certificate link."
    elif not code or len(code) > old_links.CODE_MAX:
        problem = "The link's ticket code is missing."
    elif not _looks_like_email(email):
        problem = "Enter the email address you registered with."
    if problem is not None:
        if as_page:
            return old_links.page(
                reason="invalid", kind=shown_kind, code=code[: old_links.CODE_MAX], action=action, status=422,
                error=problem, email=email[: old_links.EMAIL_MAX],
            )
        raise CustomHTTPException(422, message=problem)

    await old_links.resend(session, request, kind=kind, code=code, email=email)
    if as_page:
        return old_links.page(reason="sent", kind=kind, code=code, action=action, status=200)
    return JSONResponse({"message": old_links.GENERIC})
