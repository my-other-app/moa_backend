"""Admission: one guest, one row, with where, how and by whom.

Every way in -- a scan at a door, the volunteer app, by hand from the
attendees page, a walk-up, the offline queue -- goes through `scan` or
`admit`, so the counters, the log and the registration's own
`is_attended` mirror agree whatever the door.
"""
import logging
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional

from sqlalchemy import func, inspect, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import joinedload

from app.api.checkins import after
from app.api.checkins import doors as doors_mod
from app.api.checkins.gate_auth import GateActor, load_event
from app.api.checkins.models import CheckInReentries, CheckIns, CheckInVia, DoorKind, DoorMode, Doors
from app.api.closeout.models import DOOR_OPEN_STATUSES, EventStatus
from app.api.events import questions
from app.api.events.models import EventRegistrationsLink, Events
from app.api.events.volunteer.models import Volunteer
from app.api.missing_answers.state import Form
from app.api.templates_audience import RegistrationRole
from app.api.users.models import Users
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

WALKUP_DOMAIN = "walkup.myotherapp.in"


# --- the door ---------------------------------------------------------------------


def door_open(event: Events, now: Optional[datetime] = None) -> bool:
    # A draft refuses check-ins; so does an event that is closed or archived.
    if (getattr(event, "lifecycle", None) or EventStatus.published) not in DOOR_OPEN_STATUSES:
        return False
    mode = event.door_mode or DoorMode.open
    if mode is DoorMode.open:
        return True
    if mode is DoorMode.closed:
        return False
    now = now or datetime.now(timezone.utc)
    start = event.event_datetime
    end = start + timedelta(hours=event.duration or 0)
    return start - timedelta(minutes=opens_before(event)) <= now <= end + timedelta(minutes=shuts_after(event))


def opens_before(event: Events) -> int:
    """Minutes before the start an `auto` door opens (0 is "at the start")."""
    v = getattr(event, "open_before_minutes", None)
    return 30 if v is None else int(v)


def shuts_after(event: Events) -> int:
    """Minutes after the end an `auto` door shuts (0 is "at the end"); the
    live -> closed sweep follows it too. 30 for new events (batch 3)."""
    v = getattr(event, "close_after_minutes", None)
    return 30 if v is None else int(v)


def _code_filters(code: str) -> list:
    """What a scanned code can be, each a probe of a unique index: the
    ticket id as minted (upper case; the input is upper-cased, never the
    column, which would read every registration on the platform), then as
    typed for any legacy id that is not upper case.

    Only the ticket id, the one code that is the guest's alone. Never the
    admission number printed beside it: those run in sequence
    (MOA-0042-E123), so anyone could print a QR for an unused one. Nor the
    registration's id: it is a record's key, not an entry pass, and travels
    in places a ticket never does. Staff find a guest by name or number in
    the search, and admit them there by hand (admit, by id)."""
    code = code.strip()
    if not code:
        return []
    found = [EventRegistrationsLink.ticket_id == code.upper()]
    if code != code.upper():
        found.append(EventRegistrationsLink.ticket_id == code)
    return found


def _loaded():
    return (joinedload(EventRegistrationsLink.event).joinedload(Events.club), joinedload(EventRegistrationsLink.user))


async def lookup(session, event_id: int, code: str) -> Optional[EventRegistrationsLink]:
    """The registration on this event a scanned code names."""
    for where in _code_filters(code or ""):
        reg = await session.scalar(
            select(EventRegistrationsLink).options(*_loaded())
            .where(EventRegistrationsLink.event_id == event_id, where, EventRegistrationsLink.is_deleted == False)
        )
        if reg is not None:
            return reg
    return None


async def by_admission_no(session, event_id: int, code: str) -> Optional[EventRegistrationsLink]:
    """The guest on this event an admission number names, off
    uq_registrations_event_admission. For staff to confirm, never to admit."""
    code = (code or "").strip()
    if not code:
        return None
    return await session.scalar(
        select(EventRegistrationsLink).options(*_loaded())
        .where(EventRegistrationsLink.event_id == event_id, EventRegistrationsLink.is_deleted == False, EventRegistrationsLink.admission_no.isnot(None), func.upper(EventRegistrationsLink.admission_no) == code.upper())
    )


async def elsewhere(session, code: str) -> Optional[EventRegistrationsLink]:
    """On a miss: the same code on another event, to say WRONG_EVENT rather
    than INVALID. The same unique indexes, without the event."""
    for where in _code_filters(code or ""):
        reg = await session.scalar(
            select(EventRegistrationsLink).options(joinedload(EventRegistrationsLink.event))
            .where(where, EventRegistrationsLink.is_deleted == False).limit(1)
        )
        if reg is not None:
            return reg
    return None


async def registration_of(session, event: Events, registration_id) -> EventRegistrationsLink:
    reg = await session.scalar(
        select(EventRegistrationsLink).options(*_loaded()).where(EventRegistrationsLink.id == registration_id, EventRegistrationsLink.event_id == event.id, EventRegistrationsLink.is_deleted == False)
    )
    if reg is None:
        raise CustomHTTPException(404, message="Registration not found")
    return reg


async def check_in_of(session, registration_id) -> Optional[CheckIns]:
    return await session.scalar(select(CheckIns).options(joinedload(CheckIns.by), joinedload(CheckIns.door)).where(CheckIns.registration_id == registration_id))


def summary(reg: EventRegistrationsLink, checked_in_at=None) -> dict:
    role = getattr(reg.role, "value", reg.role) or "attendee"
    return {
        "id": reg.id, "name": reg.full_name or "", "ticket_id": reg.ticket_id, "role": str(role), "email": reg.email or None,
        "phone": reg.phone or None, "has_contact": bool(reg.email or reg.phone), "is_paid": bool(reg.is_paid) if reg.event.has_fee else True,
        "checked_in_at": checked_in_at, "badge_printed_at": getattr(reg, "badge_printed_at", None), "admission_no": getattr(reg, "admission_no", None),
        # The ticket type, when the event sells more than one (app/api/ticketing).
        "ticket_type": getattr(reg, "ticket_label", None),
        # The required questions they haven't validly answered: the door sees
        # them and may fill them in (POST gate/answers); they never stop a
        # check-in (app/api/missing_answers).
        "missing_answers": Form(reg.event.additional_details).missing_brief(reg.additional_details) if reg.event is not None else [],
    }


NO_BADGE = {"auto": False, "may_print": False, "printed_at": None, "policy": "anyone"}


def _not_admitted(outcome: str, **more) -> dict:
    return {"outcome": outcome, "attendee": None, "checked_in_at": None, "checked_in_by": None, "other_event": None, "revoked_at": None, "capture": {"ask": False, "required": False, "reason": "NOT_ADMITTED"}, "replayed": False, "badge": NO_BADGE, "hint": None, **more}


def _capture(event: Events, reg: EventRegistrationsLink) -> dict:
    if not event.capture_contact_at_gate:
        return {"ask": False, "required": False, "reason": "DISABLED"}
    if reg.phone:
        return {"ask": False, "required": False, "reason": "HAS_CONTACT"}
    return {"ask": True, "required": bool(event.require_contact_at_gate), "reason": "NO_CONTACT"}


def _by_name(ci: CheckIns) -> str:
    if ci.by is not None:
        return ci.by.full_name or ci.by.email
    if ci.via in (CheckInVia.kiosk, CheckInVia.phone):
        return "Self check-in"
    return ci.door_label or "Someone"


def _door_kind_for(via: CheckInVia) -> DoorKind:
    if via is CheckInVia.kiosk:
        return DoorKind.kiosk
    if via is CheckInVia.desk:
        return DoorKind.desk
    return DoorKind.door


async def _insert_check_in(session, values: dict) -> bool:
    """One row per guest, and one per client_ref: INSERT ... ON CONFLICT DO
    NOTHING. False when a row was already there (another door got them
    first, or this very scan was already recorded), which is not an error:
    the caller reads the row back and says what happened."""
    stmt = pg_insert(CheckIns.__table__).values(**values).on_conflict_do_nothing().returning(CheckIns.__table__.c.id)
    return (await session.execute(stmt)).first() is not None


async def admit(session, event: Events, reg: EventRegistrationsLink, *, actor: GateActor, via: CheckInVia, door_label: Optional[str] = None, client_ref: Optional[str] = None, checked_in_at: Optional[datetime] = None, scanned_at: Optional[datetime] = None, background=None) -> Optional[CheckIns]:
    """The row, and the registration's mirror of it. None when someone else
    admitted them first (or this client_ref already did): nothing is
    written then. The app's own hooks run after the response (after.py)."""
    door = actor.door if actor.door is not None and not door_label else await doors_mod.resolve(session, event.id, door_label, _door_kind_for(via))
    now = datetime.now(timezone.utc)
    when = checked_in_at or now
    row_id = uuid.uuid4()
    inserted = await _insert_check_in(session, dict(
        id=row_id, event_id=event.id, registration_id=reg.id, door_id=door.id if door else None, door_label=door.name if door else None,
        checked_in_by=actor.user_id, via=via, checked_in_at=when, scanned_at=scanned_at, client_ref=client_ref, created_at=now, updated_at=now,
    ))
    if not inserted:
        await session.commit()
        return None
    reg.is_attended = True
    reg.attended_on = when
    if actor.volunteer is not None:
        reg.volunteer_id = actor.volunteer.id
    # The guest's note, push and badges: a job committed with the check-in.
    await after.enqueue(session, after.Admitted(user_id=reg.user_id, event_id=event.id, event_name=event.name, club_id=event.club_id))
    # The event's quest, when it has one switched on (app/api/quests): a check-in task.
    from app.api.quests import signals as quests

    await quests.touch(session, event.id, ("checked_in",), registration_id=reg.id)
    # Every check-in is made here (the gate, the scanners' offline queue, by
    # hand, kiosks, self check-in, volunteers, walk-ups): told once (app/api/webhooks_out).
    from app.api.webhooks_out import signals as webhooks

    await webhooks.checkin_created(session, SimpleNamespace(id=row_id, event_id=event.id), club_id=event.club_id)
    await session.commit()
    return await check_in_of(session, reg.id)


async def scan(session, event: Events, *, code: Optional[str] = None, door_label: Optional[str], client_ref: Optional[str], scanned_at: Optional[datetime], actor: GateActor, via: CheckInVia = CheckInVia.gate, background=None, registration: Optional[EventRegistrationsLink] = None, again: bool = False) -> dict:
    """The hot path. Idempotent on `client_ref`. Seven outcomes, all answered, none raised.

    Every read is an index probe: the code on this event (the ticket id's
    unique index), and only on a miss the same code anywhere, for
    WRONG_EVENT. A race with another door is settled by the unique keys on
    check_ins, never by an error.

    `registration`: a guest a person already picked out, instead of a code
    (check_in_by_hand, the kiosk's verified self check-in); the rest of the
    path is the same. A code is only ever a ticket id (_code_filters).

    A scan at a station or a swag desk (app/api/quests) is never an
    admission: it goes to quests.gate and comes back from there. Which door
    a scan is at is decided as an admission's is: the label, else the door
    link's door. Every other door goes on exactly as below."""
    from app.api.quests import gate as quest_gate

    quest_door = await quest_gate.door_at(session, event, actor, door_label)
    if quest_door is not None:
        return await quest_gate.scan_at(session, event, quest_door, code=code, registration=registration, client_ref=client_ref, scanned_at=scanned_at, actor=actor, via=via)
    reg = registration if registration is not None else await lookup(session, event.id, code or "")
    if reg is None:
        code = code or ""
        other = await elsewhere(session, code)
        # A ticket of an event that has since been deleted is for no event:
        # its event does not load (soft-deleted rows are hidden), and it is
        # answered as not a ticket rather than raising at the door.
        if other is not None and other.event_id != event.id and other.event is not None:
            return _not_admitted("WRONG_EVENT", other_event={"name": other.event.name, "starts_at": other.event.event_datetime})
        holder = await by_admission_no(session, event.id, code)
        if holder is not None:
            # The number printed under the QR, typed in: not a ticket, so not
            # admitted. Who holds it comes back for a person to confirm, and
            # admit by hand (POST /gate/check-in/{id}).
            return _not_admitted("INVALID", attendee=summary(holder), hint="ADMISSION_NUMBER")
        return _not_admitted("INVALID")
    if reg.ticket_revoked_at is not None:
        return _not_admitted("REVOKED", attendee=summary(reg), revoked_at=reg.ticket_revoked_at)
    existing = await check_in_of(session, reg.id)
    if existing is None and reg.is_attended:
        # Marked present before admissions were recorded: the mirror is the
        # record, so give it a row rather than admit them twice. Two doors
        # doing this at once both land on the one row.
        await _insert_check_in(session, dict(
            id=uuid.uuid4(), event_id=event.id, registration_id=reg.id, via=CheckInVia.desk,
            checked_in_at=reg.attended_on or datetime.now(timezone.utc),
            created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
        ))
        await session.commit()
        existing = await check_in_of(session, reg.id)
    if existing is not None:
        if again and not (client_ref and existing.client_ref == client_ref):
            return await let_in_again(session, event, reg, existing, door_label=door_label, client_ref=client_ref, scanned_at=scanned_at, actor=actor, via=via)
        return _already(event, reg, existing, client_ref, actor)
    if not door_open(event):
        return _not_admitted("EVENT_NOT_OPEN", attendee=summary(reg))
    if event.has_fee and not reg.is_paid:
        return _not_admitted("UNPAID", attendee=summary(reg))
    now = datetime.now(timezone.utc)
    when = now
    if scanned_at is not None and scanned_at.tzinfo is None:
        # A device time with no offset is UTC (ScanBody reads it so too),
        # never compared as it is with an aware one, which raised.
        scanned_at = scanned_at.replace(tzinfo=timezone.utc)
    if via is CheckInVia.offline_sync and scanned_at is not None and scanned_at <= now and now - scanned_at < timedelta(hours=24):
        when = scanned_at
    row = await admit(session, event, reg, actor=actor, via=via, door_label=door_label, client_ref=client_ref, checked_in_at=when, scanned_at=scanned_at, background=background)
    if row is None:
        # Lost a race to another door, or this client_ref already committed:
        # the row that won says what happened.
        existing = await check_in_of(session, reg.id)
        if existing is None:
            # The client_ref was used for someone else: a device bug, not a guest.
            return _not_admitted("INVALID", attendee=summary(reg), error="That scan reference was already used for another guest.")
        return _already(event, reg, existing, client_ref, actor)
    from app.api.idcards.service import badge_for_scan

    return {
        "outcome": "CHECKED_IN", "attendee": summary(reg, row.checked_in_at), "checked_in_at": row.checked_in_at, "checked_in_by": None, "other_event": None,
        "revoked_at": None, "capture": _capture(event, reg), "replayed": False, "badge": badge_for_scan(event, reg, actor, admitted=True),
    }


def _already(event: Events, reg: EventRegistrationsLink, existing: CheckIns, client_ref: Optional[str], actor: GateActor) -> dict:
    from app.api.idcards.service import badge_for_scan

    replay = bool(client_ref) and existing.client_ref == client_ref
    return {
        "outcome": "CHECKED_IN" if replay else "ALREADY_CHECKED_IN", "attendee": summary(reg, existing.checked_in_at), "checked_in_at": existing.checked_in_at,
        "checked_in_by": {"name": _by_name(existing), "door": existing.door_label or "—"}, "other_event": None, "revoked_at": None, "capture": _capture(event, reg), "replayed": replay,
        # A second scan is a resweep: the card prints only on a first admission.
        "badge": {**badge_for_scan(event, reg, actor, admitted=False), "auto": False},
        "again": False, "reentries": int(existing.reentry_count or 0), "may_let_in_again": actor.may_let_in_again,
    }


# --- letting a guest in again (batch 21, owner decision 11 Dec) -------------------


ORGANISER_ONLY = "ORGANISER_ONLY"
ORGANISER_ONLY_MESSAGE = "Only an organiser can let someone who is already in through again."


async def let_in_again(session, event: Events, reg: EventRegistrationsLink, existing: CheckIns, *, door_label: Optional[str], client_ref: Optional[str], scanned_at: Optional[datetime], actor: GateActor, via: CheckInVia) -> dict:
    """An organiser's override: the guest is already in and is let in once
    more, recorded as a re-entry (who, when, which door) and counted on the
    check-in. Anyone else gets "Already in", nothing written. The door must
    be open, as for a first admission. Idempotent on `client_ref`."""
    if not actor.may_let_in_again:
        # The routes refuse this with 403 first; the offline batch answers it here.
        return {**_already(event, reg, existing, client_ref, actor), "error": ORGANISER_ONLY_MESSAGE}
    if not door_open(event):
        return {**_not_admitted("EVENT_NOT_OPEN", attendee=summary(reg, existing.checked_in_at)), "reentries": int(existing.reentry_count or 0), "may_let_in_again": True}
    ref = client_ref or f"again-{uuid.uuid4().hex}"
    door = actor.door if actor.door is not None and not door_label else await doors_mod.resolve(session, event.id, door_label, _door_kind_for(via))
    now = datetime.now(timezone.utc)
    when = now
    if via is CheckInVia.offline_sync and scanned_at is not None:
        scanned_at = scanned_at if scanned_at.tzinfo is not None else scanned_at.replace(tzinfo=timezone.utc)
        if scanned_at <= now and now - scanned_at < timedelta(hours=24):
            when = scanned_at
    stmt = pg_insert(CheckInReentries.__table__).values(
        event_id=event.id, check_in_id=existing.id, registration_id=reg.id, door_id=door.id if door else None, door_label=door.name if door else None,
        let_in_by=actor.user_id, via=via.value, client_ref=ref, let_in_at=when, created_at=now,
    ).on_conflict_do_nothing(index_elements=["event_id", "client_ref"]).returning(CheckInReentries.__table__.c.id)
    inserted = (await session.execute(stmt)).first() is not None
    if inserted:
        from sqlalchemy import update

        await session.execute(
            update(CheckIns).where(CheckIns.id == existing.id)
            .values(reentry_count=CheckIns.reentry_count + 1, last_reentry_at=func.greatest(func.coalesce(CheckIns.last_reentry_at, when), when))
            .execution_options(synchronize_session=False)
        )
        logger.info("guest %s let in again at event %s by %s", reg.id, event.id, actor.name)
    await session.commit()
    existing = await session.scalar(
        select(CheckIns).options(joinedload(CheckIns.by), joinedload(CheckIns.door)).where(CheckIns.id == existing.id).execution_options(populate_existing=True)
    )
    from app.api.idcards.service import badge_for_scan

    return {
        "outcome": "CHECKED_IN", "attendee": summary(reg, existing.checked_in_at), "checked_in_at": existing.checked_in_at,
        "checked_in_by": {"name": _by_name(existing), "door": existing.door_label or "—"},
        "other_event": None, "revoked_at": None, "capture": _capture(event, reg), "replayed": not inserted,
        "badge": {**badge_for_scan(event, reg, actor, admitted=False), "auto": False},
        "again": True, "reentries": int(existing.reentry_count or 0), "may_let_in_again": True,
    }


#: A scan the server could not record just now. INVALID, as the consoles and
#: the app already read it, and `retry`: the device keeps it and sends it
#: again. Its outcome says nothing about the ticket.
NOT_RECORDED = "This scan could not be recorded just now. Keep it and send it again."


def _send_again() -> dict:
    return {**_not_admitted("INVALID", error=NOT_RECORDED), "retry": True}


async def scan_batch(session, event: Events, scans: list[dict], actor: GateActor, background=None) -> list[dict]:
    """The offline queue drained: each scan independently idempotent, and
    each on its own SAVEPOINT. One that fails (a broken statement, a dropped
    connection, a bad stored answer) is undone alone and answered INVALID
    with `retry: true`, and the scans after it still land.

    Nothing a rollback expired is used again. Rolling back the session's
    transaction expires every row it holds, and the next scan's first read
    of the event or the actor then raised MissingGreenlet: one bad scan
    failed every scan after it in the batch, and the consoles dropped them
    all. After a failure the event is read again, and so is any of the
    actor's rows the rollback expired."""
    event_id = event.id
    out = []
    for i, s in enumerate(scans):
        ref = s["client_ref"]
        savepoint = await session.begin_nested()
        try:
            if s.get("test_mode"):
                # Batch 14: a test scan from the offline queue: recorded as a test, nobody admitted.
                from app.api.checkins import test_mode

                res = await test_mode.scan(session, event, code=s["code"], door_label=s.get("door"), client_ref=ref, scanned_at=s.get("scanned_at"), actor=actor, via=CheckInVia.offline_sync, again=bool(s.get("again")))
            else:
                # Batch 21: an offline "Let in again" follows the same rule (organisers only).
                res = await scan(session, event, code=s["code"], door_label=s.get("door"), client_ref=ref, scanned_at=s.get("scanned_at"), actor=actor, via=CheckInVia.offline_sync, background=background, again=bool(s.get("again")))
            # Recording an admission commits, which ends the savepoint with
            # the transaction; a scan that recorded nothing releases it here.
            if savepoint.is_active:
                await savepoint.commit()
        except Exception:
            logger.exception("offline scan %s on event %s failed; the device is asked to send it again", ref, event_id)
            res = _send_again()
            try:
                event = await _after_failed_scan(session, savepoint, event_id, actor)
            except Exception:
                # The database is not answering: nothing after this can be
                # recorded either, so every scan left is asked for again.
                logger.exception("offline batch on event %s stopped at scan %s; %d scan(s) asked for again", event_id, ref, len(scans) - i)
                out.extend({"client_ref": rest["client_ref"], "response": _send_again()} for rest in scans[i:])
                return out
        out.append({"client_ref": ref, "response": res})
    return out


async def _after_failed_scan(session, savepoint, event_id: int, actor: GateActor) -> Events:
    """Undo a failed scan, then read again what the undoing expired."""
    if session.in_nested_transaction():
        # Still inside this scan's savepoint (a failed flush leaves it
        # inactive, not closed): only its work goes, and only the rows it
        # changed expire.
        await savepoint.rollback()
    else:
        # It failed after its admission committed: that stays (a replay of
        # the same client_ref finds it), and what came after goes. Every row
        # the session holds expires.
        await session.rollback()
    event = await load_event(session, event_id)
    for row in (actor.user, actor.door, actor.volunteer):
        if row is not None and inspect(row).expired_attributes:
            await session.refresh(row)
    return event


async def check_in_by_hand(session, event: Events, registration_id, door_label: Optional[str], actor: GateActor, background=None, again: bool = False, client_ref: Optional[str] = None) -> dict:
    """Someone already on the list, with nothing to scan: the same path as a
    scan, recorded as by hand at the desk. Staff found them first (by name,
    email, ticket or admission number), so a person has confirmed who it is.
    `again` (batch 21): "Let in again" for a guest already in (organisers only)."""
    reg = await registration_of(session, event, registration_id)
    return await scan(session, event, registration=reg, door_label=door_label or "Desk", client_ref=client_ref or f"hand-{uuid.uuid4().hex}", scanned_at=None, actor=actor, via=CheckInVia.desk, background=background, again=again)


async def undo(session, event: Events, registration_id, actor: GateActor) -> dict:
    reg = await registration_of(session, event, registration_id)
    row = await check_in_of(session, reg.id)
    if row is None:
        raise CustomHTTPException(404, message="They are not checked in, so there is nothing to undo.")
    # Described before it goes (app/api/webhooks_out).
    from app.api.webhooks_out import signals as webhooks

    await webhooks.checkin_deleted(session, row, event)
    await session.delete(row)
    reg.is_attended = False
    reg.attended_on = None
    await session.commit()
    logger.info("check-in undone for %s by %s", reg.ticket_id, actor.name)
    return {"ok": True}


# --- walk-ups ------------------------------------------------------------------------


def _walkup_result(reg: EventRegistrationsLink, *, checked_in: bool, ticket_sent: bool, checked_in_at=None) -> dict:
    return {"outcome": "REGISTERED", "attendee": summary(reg, checked_in_at), "duplicate_of": None, "duplicate_by": None, "checked_in": checked_in, "ticket_sent": ticket_sent}


def _duplicate(reg: EventRegistrationsLink, by: str) -> dict:
    return {"outcome": "DUPLICATE", "attendee": None, "duplicate_of": {"id": reg.id, "name": reg.full_name or ""}, "duplicate_by": by, "checked_in": False, "ticket_sent": False}


async def walkup(session, event: Events, body, actor: GateActor, background_tasks=None) -> dict:
    """Register someone standing at the door and let them in. One contact is
    enough to tell people apart; with none, a namesake on the list is asked
    about first."""
    if not door_open(event):
        return {"outcome": "EVENT_NOT_OPEN", "attendee": None, "duplicate_of": None, "duplicate_by": None, "checked_in": False, "ticket_sent": False}
    from app.api.quests import gate as quest_gate

    if await quest_gate.door_at(session, event, actor, body.door) is not None:
        raise CustomHTTPException(409, message="Walk-ups are registered at an entrance, not at a station or the swag desk.", error_code="QUEST_DOOR_NO_WALKUPS")
    role = RegistrationRole(body.role)
    if role is not RegistrationRole.attendee and not actor.full:
        raise CustomHTTPException(422, message="Only the organiser can register a speaker or staff at the door.", errors={"fields": {"role": "Pick attendee."}})
    name = " ".join(body.name.split())
    email = (str(body.email).strip().lower() if body.email else None) or None
    phone = (body.phone or "").strip() or None

    replay = await session.scalar(select(CheckIns).options(joinedload(CheckIns.registration).options(*_loaded())).where(CheckIns.client_ref == body.client_ref))
    if replay is not None:
        return _walkup_result(replay.registration, checked_in=True, ticket_sent=bool(replay.registration.email and not replay.registration.email.endswith(WALKUP_DOMAIN)), checked_in_at=replay.checked_in_at)

    active = select(EventRegistrationsLink).options(*_loaded()).where(EventRegistrationsLink.event_id == event.id, EventRegistrationsLink.is_deleted == False)
    if email:
        dup = await session.scalar(active.where(func.lower(EventRegistrationsLink.email) == email))
        if dup is not None:
            return _duplicate(dup, "CONTACT")
    if phone:
        dup = await session.scalar(active.where(EventRegistrationsLink.phone == phone))
        if dup is not None:
            return _duplicate(dup, "CONTACT")
    ticket_type_id = await _walkup_type(session, event, getattr(body, "ticket_type_id", None))
    if not email and not phone and not body.confirm_new:
        same = await session.scalar(active.where(func.lower(EventRegistrationsLink.full_name) == name.lower()).order_by(EventRegistrationsLink.created_at))
        if same is not None:
            return _duplicate(same, "NAME")

    from app.api.events.registration.service import register_event
    from app.api.users import service as user_service
    from app.api.users.models import UserTypes

    # A guest with no email still needs an account to hang the ticket on.
    account_email = email or f"walkup-{uuid.uuid4().hex[:12]}@{WALKUP_DOMAIN}"
    user = await user_service.get_non_club_user_by_email(session, account_email) if email else None
    if user is None:
        user = await user_service.create_user(session=session, full_name=name, email=account_email, phone=phone, provider="email", user_type=UserTypes.guest)
    if user is None:
        raise CustomHTTPException(400, message="The guest account could not be created")
    data = await register_event(
        session=session, full_name=name, email=account_email, phone=phone, user_id=user.id, event_id=event.id,
        additional_details=body.custom_fields or None, role=role, notify=False, relaxed_fields=True,
        store_picks=body.store or None, by_organiser=True, ticket_type_id=ticket_type_id,
    )
    reg = await registration_of(session, event, data["event_registration_id"])
    reg.walk_up = True
    await session.commit()
    from app.api.ledger import book as ledger_book
    from app.api.ledger import service as ledger

    if event.has_fee and not reg.is_paid:
        # Paid at the door; the desk takes the money (and the ledger has it as cash).
        reg.is_paid = True
        reg.paid_amount = reg.actual_amount
        await ledger.sync_registration(session, reg, kind=ledger_book.DESK_SALE, channel=ledger.DESK)
        from app.api.webhooks_out import signals as webhooks

        await webhooks.registration_paid(session, reg.id, club_id=event.club_id)
        await session.commit()
    # Whatever they took from the shelf is paid at the desk too.
    from app.api.store import service as store

    pending = await store.pending_for(session, reg.id)
    if pending is not None:
        await store.mark_paid(session, pending)
        await ledger.sync_registration(session, reg, kind=ledger_book.DESK_SALE, channel=ledger.DESK)
        await session.commit()

    via = CheckInVia.desk if actor.full and actor.door is None else CheckInVia.walkup
    checks_in = True if via is CheckInVia.walkup else bool(event.spot_registration_checks_in)
    row = None
    if checks_in:
        row = await admit(session, event, reg, actor=actor, via=via, door_label=body.door, client_ref=body.client_ref, background=background_tasks)
    sent = False
    if email:
        from app.api.deliveries import service as deliveries

        try:
            await deliveries.send_ticket(session, event, reg, background_tasks)
            sent = True
        except Exception:
            logger.exception("walk-up ticket email could not be queued")
    return _walkup_result(reg, checked_in=row is not None, ticket_sent=sent, checked_in_at=row.checked_in_at if row else None)


# --- around the gate ----------------------------------------------------------------


#: The fewest characters a search looks with. A shorter one finds only an
#: admission number typed whole: two letters matched most of a hall.
SEARCH_MIN = 3


async def search(session, event: Events, q: str, *, whole_codes: bool = False) -> list[dict]:
    """Staff looking someone up: by name, email, ticket or admission number.
    An admission number typed whole comes first, off its own index
    (uq_registrations_event_admission); a person then admits them by hand.

    `whole_codes` (door staff, who read the rows masked): an email or a
    ticket id matches only typed whole, so the search cannot be walked a
    character at a time to spell out what the mask hides."""
    q = (q or "").strip()
    if not q:
        return []
    exact = await by_admission_no(session, event.id, q)
    if len(q) < SEARCH_MIN:
        return [summary(exact, exact.attended_on if exact.is_attended else None)] if exact is not None else []
    pat = f"%{q}%"
    R = EventRegistrationsLink
    if whole_codes:
        found = or_(R.full_name.ilike(pat), R.admission_no.ilike(pat), func.lower(R.email) == q.lower(), *_code_filters(q))
    else:
        found = or_(R.full_name.ilike(pat), R.email.ilike(pat), R.ticket_id.ilike(pat), R.admission_no.ilike(pat))
    regs = list(
        await session.scalars(
            select(R).options(*_loaded())
            .where(R.event_id == event.id, R.is_deleted == False, found)  # noqa: E712
            .order_by(R.full_name).limit(8)
        )
    )
    if exact is not None:
        regs = [exact, *[r for r in regs if r.id != exact.id]][:8]
    return [summary(r, r.attended_on if r.is_attended else None) for r in regs]


async def capture_contact(session, event: Events, registration_id, phone: str) -> dict:
    reg = await registration_of(session, event, registration_id)
    from app.api.webhooks_out import signals as webhooks

    webhooks_before = await webhooks.registration_before(session, reg, club_id=event.club_id)
    phone = " ".join(phone.split())
    reg.phone = phone
    await webhooks.registration_updated(session, reg, webhooks_before, club_id=event.club_id)
    await session.commit()
    shared = list(
        await session.scalars(
            select(EventRegistrationsLink.full_name).where(EventRegistrationsLink.event_id == event.id, EventRegistrationsLink.phone == phone, EventRegistrationsLink.id != reg.id, EventRegistrationsLink.is_deleted == False)
        )
    )
    return {"phone": phone, "shared_with": [s or "" for s in shared]}


async def counters(session, event_id: int) -> dict:
    registered = await session.scalar(select(func.count()).select_from(EventRegistrationsLink).where(EventRegistrationsLink.event_id == event_id, EventRegistrationsLink.is_deleted == False)) or 0
    checked_in = await session.scalar(select(func.count()).select_from(CheckIns).where(CheckIns.event_id == event_id)) or 0
    return {"registered": registered, "checked_in": checked_in}


def gate_settings(event: Events) -> dict:
    return {
        "door_mode": (event.door_mode or DoorMode.open).value, "close_after_minutes": shuts_after(event),
        "open_before_minutes": opens_before(event),
        "spot_registration_checks_in": bool(event.spot_registration_checks_in), "capture_contact_at_gate": bool(event.capture_contact_at_gate),
        "require_contact_at_gate": bool(event.require_contact_at_gate),
    }


async def update_gate_settings(session, event: Events, body) -> dict:
    changes = body.model_dump(exclude_unset=True)
    if "door_mode" in changes and changes["door_mode"] is not None:
        event.door_mode = DoorMode(changes["door_mode"])
    for key in ("close_after_minutes", "open_before_minutes", "spot_registration_checks_in", "capture_contact_at_gate", "require_contact_at_gate"):
        if changes.get(key) is not None:
            setattr(event, key, changes[key])
    await session.commit()
    return gate_settings(event)


async def context(session, event: Events, actor: GateActor) -> dict:
    from app.api.quests import gate as quest_gate

    knows_quests = quest_gate.aware(actor)
    doors = [d for d in await doors_mod.options(session, event.id) if d.kind is not DoorKind.kiosk]
    expected = actor.door.id if actor.door is not None else (actor.volunteer.door_id if actor.volunteer is not None else None)
    if not knows_quests:
        # A console from before quests sees the entrances only, as before: it
        # never picks a station or a swag desk to scan at.
        quest_ids = {d.id for d in doors if d.purpose is not None}
        if expected is not None and (expected in quest_ids or (actor.door is not None and actor.door.purpose is not None)):
            expected = None
        doors = [d for d in doors if d.purpose is None]
    club = event.club
    return {
        "event": {
            "id": event.id, "name": event.name, "code": f"E{event.id}", "org_name": club.name if club else "", "door_open": door_open(event), **gate_settings(event),
            "has_fee": bool(event.has_fee), "starts_at": event.event_datetime, "ticket_example": "MOA-XXXXX-XXXXX",
            "auto_print_badges": bool(event.auto_print_badges), "reprint_policy": (event.reprint_policy.value if event.reprint_policy else "anyone"),
        },
        "permissions": actor.permissions,
        "counters": await counters(session, event.id),
        "walkup_roles": [r.value for r in RegistrationRole] if actor.full else ["attendee"],
        "doors": [{"id": d.id, "name": d.name, "kind": d.kind.value, **({"purpose": d.purpose} if knows_quests else {})} for d in doors],
        "expected_door_id": expected,
        # As every read sends a form: a conditional question as not required (questions.wire).
        "guest_fields": questions.wire_all(event.additional_details),
        "me": {"name": actor.name, "kind": actor.kind},
        # Whether there is anything to hand out: the console shows the merch tab only then.
        "has_merch": await _has_merch(session, event.id),
        "has_store": bool(getattr(event, "merch_enabled", False)),
        "quests": await quest_gate.context_block(session, event, actor) if knows_quests else None,
        "printers": {"online": await _printers_online(session, event.id)},
        # Batch 13 (club F8.4): what a walk-up can be sold.
        "door_ticket_types": [{"id": t.id, "name": t.name, "price": float(t.price or 0)} for t in await door_types(session, event.id)],
    }


async def door_types(session, event_id: int) -> list:
    """The event's "Sell at the door" ticket types, in sort order."""
    from app.api.ticketing import types as ticket_types

    return [t for t in await ticket_types.live(session, event_id) if t.sell_at_door]


async def _walkup_type(session, event: Events, wanted: Optional[int]) -> Optional[int]:
    """The ticket type a walk-up gets (batch 13): the one the door picked,
    which must be sold at the door; else the first sold at the door; else
    None (the event's default, as before)."""
    at_door = await door_types(session, event.id)
    if wanted is not None:
        if not any(t.id == wanted for t in at_door):
            raise CustomHTTPException(422, message="That ticket isn't sold at the door.", error_code="TICKET_TYPE_NOT_AT_DOOR",
                                      errors={"fields": {"ticket_type_id": "Pick one of the door's tickets."}})
        return wanted
    return at_door[0].id if at_door else None


async def _printers_online(session, event_id: int) -> int:
    from app.api.kiosk import print_requests

    return await print_requests.printers_online(session, event_id)


async def _has_merch(session, event_id: int) -> bool:
    from app.api.merch.models import MerchItems

    return bool(await session.scalar(select(func.count()).select_from(MerchItems).where(MerchItems.event_id == event_id)))


# --- the team ----------------------------------------------------------------------


async def team(session, event: Events) -> dict:
    from app.api.cohosts import access as cohosts
    from app.api.reports.service import avatar, picture_options

    # The event's volunteers, and the club-wide ones of its club and of each
    # club co-hosting it (they work its door: checkins.gate_auth).
    clubs = [c for c in (event.club_id, *await cohosts.cohost_club_ids(session, event.id)) if c is not None]
    rows = (
        await session.execute(
            select(Volunteer, Users)
            .outerjoin(Users, Users.id == Volunteer.user_id)
            .where(Volunteer.is_deleted == False, or_(Volunteer.event_id == event.id, Volunteer.club_id.in_(clubs)))
            # Each volunteer's picture, loaded for the whole team at once.
            .options(*picture_options())
            .order_by(Volunteer.created_at)
        )
    ).all()
    counts = dict((await session.execute(select(CheckIns.checked_in_by, func.count()).where(CheckIns.event_id == event.id, CheckIns.checked_in_by.isnot(None)).group_by(CheckIns.checked_in_by))).all())
    # Read, not lazy-loaded: the club's account is not in the session when a
    # co-host or an admin opens the page.
    owner = await session.get(Users, event.club.user_id) if event.club is not None and event.club.user_id else None
    return {
        "owner": {"name": (owner.full_name if owner else None) or (event.club.name if event.club else ""), "email": owner.email if owner else None},
        "volunteers": [
            {
                "id": v.id, "email": v.email, "name": person.full_name if person else None, "user_id": v.user_id, "is_approved": v.is_approved, "confirmed_at": v.confirmed_at, "invited_at": v.created_at, "scope": "event" if v.event_id == event.id else "club",
                "can_check_in": v.can_check_in, "can_walkup": v.can_walkup, "can_merch": v.can_merch, "door_id": v.door_id, "check_ins": counts.get(v.user_id, 0) if v.user_id else 0,
                "avatar": avatar(person),
            }
            for v, person in rows
        ],
        "doors": await doors_mod.list_doors(session, event),
        "settings": gate_settings(event),
    }


async def update_volunteer(session, event: Events, volunteer_id: int, body) -> Volunteer:
    v = await session.scalar(select(Volunteer).where(Volunteer.id == volunteer_id, Volunteer.is_deleted == False, or_(Volunteer.event_id == event.id, Volunteer.club_id == event.club_id)))
    if v is None:
        raise CustomHTTPException(404, message="That volunteer is not on this event's team.")
    changes = body.model_dump(exclude_unset=True)
    for key in ("can_check_in", "can_walkup", "can_merch"):
        if changes.get(key) is not None:
            setattr(v, key, changes[key])
    if changes.get("clear_door"):
        v.door_id = None
    elif changes.get("door_id") is not None:
        door = await doors_mod.door_of(session, event, changes["door_id"])
        v.door_id = door.id
    await session.commit()
    return v


# --- the log ----------------------------------------------------------------------


def _log_query(event_id: int, *, q: Optional[str] = None, door_id=None, via: Optional[str] = None, by: Optional[int] = None):
    """The check-in log's rows for the filters, with registration, door and staff."""
    base = (
        select(CheckIns, EventRegistrationsLink, Doors, Users)
        .select_from(CheckIns)
        .join(EventRegistrationsLink, EventRegistrationsLink.id == CheckIns.registration_id)
        .outerjoin(Doors, Doors.id == CheckIns.door_id)
        .outerjoin(Users, Users.id == CheckIns.checked_in_by)
        .where(CheckIns.event_id == event_id)
    )
    if q and q.strip():
        t = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{t}%"
        base = base.where(or_(EventRegistrationsLink.full_name.ilike(pat), EventRegistrationsLink.email.ilike(pat), EventRegistrationsLink.ticket_id.ilike(pat)))
    if door_id is not None:
        base = base.where(CheckIns.door_id == door_id)
    if via:
        base = base.where(CheckIns.via == CheckInVia(via))
    if by is not None:
        base = base.where(CheckIns.checked_in_by == by)
    return base


LOG_EXPORT_HEADERS = ["name", "email", "ticket_id", "role", "door", "via", "checked_in_at", "recorded_at", "by"]


async def log_export_rows(session, event: Events, *, q: Optional[str] = None, door_id=None, via: Optional[str] = None, by: Optional[int] = None, order: str = "newest"):
    """Every admission for the filters, off a server-side cursor a batch at a time (the CSV export)."""
    direction = CheckIns.checked_in_at.asc() if order == "oldest" else CheckIns.checked_in_at.desc()
    stmt = _log_query(event.id, q=q, door_id=door_id, via=via, by=by).order_by(direction, CheckIns.id).execution_options(yield_per=2000)
    result = await session.stream(stmt)
    async for batch in result.partitions(2000):
        for ci, reg, door, user in batch:
            role = getattr(reg.role, "value", reg.role) or "attendee"
            yield [
                reg.full_name or "", reg.email or "", reg.ticket_id, str(role), door.name if door else (ci.door_label or "No door"),
                ci.via.value, ci.checked_in_at, ci.created_at,
                (user.full_name or user.email) if user else ("Kiosk" if ci.via is CheckInVia.kiosk else ""),
            ]


async def log(session, event: Events, *, q: Optional[str] = None, door_id=None, via: Optional[str] = None, by: Optional[int] = None, order: str = "newest", page: int = 1, page_size: int = 50) -> dict:
    """Every admission, with filters; the facets always describe the whole
    event so the chips never vanish while a filter is on."""
    base = _log_query(event.id, q=q, door_id=door_id, via=via, by=by)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    page = max(1, page)
    page_size = max(1, min(page_size, 200))
    direction = CheckIns.checked_in_at.asc() if order == "oldest" else CheckIns.checked_in_at.desc()
    rows = (await session.execute(base.order_by(direction, CheckIns.id).limit(page_size).offset((page - 1) * page_size))).all()
    items = []
    for ci, reg, door, user in rows:
        role = getattr(reg.role, "value", reg.role) or "attendee"
        items.append({
            "id": ci.id, "registration_id": reg.id, "name": reg.full_name or "", "email": reg.email or None, "ticket_id": reg.ticket_id, "role": str(role),
            "door": {"id": door.id if door else None, "name": door.name if door else (ci.door_label or "No door"), "kind": door.kind.value if door else "door"},
            "via": ci.via.value, "checked_in_at": ci.checked_in_at, "recorded_at": ci.created_at,
            "by": {"kind": "PERSON" if user else ("KIOSK" if ci.via is CheckInVia.kiosk else "NOBODY"), "id": user.id if user else None, "name": (user.full_name or user.email) if user else None},
            # Batch 21: let in again by an organiser (check_in_reentries).
            "again": bool(ci.reentry_count), "re_entries": int(ci.reentry_count or 0), "last_again_at": ci.last_reentry_at,
        })
    doors_f = (
        await session.execute(
            select(CheckIns.door_id, Doors.name, Doors.kind, func.count()).select_from(CheckIns).outerjoin(Doors, Doors.id == CheckIns.door_id).where(CheckIns.event_id == event.id).group_by(CheckIns.door_id, Doors.name, Doors.kind, Doors.sort_order).order_by(Doors.sort_order.nulls_last(), func.count().desc())
        )
    ).all()
    vias = (await session.execute(select(CheckIns.via, func.count()).where(CheckIns.event_id == event.id).group_by(CheckIns.via))).all()
    staff = (await session.execute(select(Users.id, Users.full_name, Users.email, func.count()).select_from(CheckIns).join(Users, Users.id == CheckIns.checked_in_by).where(CheckIns.event_id == event.id).group_by(Users.id, Users.full_name, Users.email).order_by(func.count().desc()))).all()
    first_last = (await session.execute(select(func.min(CheckIns.checked_in_at), func.max(CheckIns.checked_in_at), func.count()).where(CheckIns.event_id == event.id))).one()
    again_n = (await session.execute(select(func.sum(CheckIns.reentry_count), func.count().filter(CheckIns.reentry_count > 0)).where(CheckIns.event_id == event.id))).one()
    return {
        "items": items, "total": total, "page": page, "page_size": page_size,
        "facets": {
            "total": first_last[2] or 0,
            "doors": [{"id": did, "name": name or "No door", "kind": kind.value if kind else "door", "count": n} for did, name, kind, n in doors_f],
            "methods": [{"via": v.value, "count": n} for v, n in vias],
            "staff": [{"id": uid, "name": name or email, "count": n} for uid, name, email, n in staff],
            "first_at": first_last[0], "last_at": first_last[1],
            # Batch 21: re-entries (guests let in again), and how many guests.
            "re_entries": int(again_n[0] or 0), "re_entered_guests": int(again_n[1] or 0),
        },
    }
