"""Door test mode (batch 14, owner decision 10 Dec).

The door console (or the session) says `test_mode: true` -- in the scan's
body, or the `X-Gate-Test-Mode: 1` header for every request of a session --
and only those scans are tests. A test scan:

- reads the ticket exactly as a real scan does and answers what a real scan
  would have said (`outcome`), with `test_mode: true` and `test {would_admit,
  door_open}`;
- never admits anyone: nothing is written to check_ins or the registration,
  no job, push, quest, webhook or card print runs;
- is recorded in door_test_scans (one row per event and client_ref, so a
  retry is recorded once) and is left out of every figure. The analytics'
  `test_scans` counts these rows.

This replaces batch 13's "a check-in before the doors open is a test scan":
a real early admission now counts as an admission.
"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.checkins import doors as doors_mod
from app.api.checkins.models import CheckIns, CheckInVia, DoorTestScans

HEADER = "X-Gate-Test-Mode"


def from_header(request) -> bool:
    v = (request.headers.get(HEADER) or "").strip().lower()
    return v in ("1", "true", "yes", "on")


async def scan(session, event, *, code: Optional[str] = None, registration=None, door_label: Optional[str], client_ref: str, scanned_at: Optional[datetime], actor, via: CheckInVia = CheckInVia.gate) -> dict:
    """What a real scan would answer, recorded as a test and nothing else."""
    from app.api.checkins import service

    reg = registration if registration is not None else await service.lookup(session, event.id, code or "")
    door_is_open = service.door_open(event)
    if reg is None:
        other = await service.elsewhere(session, code or "")
        if other is not None and other.event_id != event.id and other.event is not None:
            out = service._not_admitted("WRONG_EVENT", other_event={"name": other.event.name, "starts_at": other.event.event_datetime})
        else:
            holder = await service.by_admission_no(session, event.id, code or "")
            out = service._not_admitted("INVALID", attendee=service.summary(holder), hint="ADMISSION_NUMBER") if holder is not None else service._not_admitted("INVALID")
    elif reg.ticket_revoked_at is not None:
        out = service._not_admitted("REVOKED", attendee=service.summary(reg), revoked_at=reg.ticket_revoked_at)
    else:
        existing = await session.scalar(select(CheckIns).where(CheckIns.registration_id == reg.id))
        if existing is not None or reg.is_attended:
            at = existing.checked_in_at if existing is not None else reg.attended_on
            out = {**service._not_admitted("ALREADY_CHECKED_IN", attendee=service.summary(reg, at)), "checked_in_at": at,
                   "checked_in_by": {"name": service._by_name(existing) if existing is not None else "Someone", "door": (existing.door_label if existing is not None else None) or "—"}}
        elif event.has_fee and not reg.is_paid:
            out = service._not_admitted("UNPAID", attendee=service.summary(reg))
        else:
            # Would be admitted (the door's hours aside: `test.door_open` says them).
            out = {**service._not_admitted("CHECKED_IN", attendee=service.summary(reg)), "capture": {"ask": False, "required": False, "reason": "TEST_MODE"}}
    would_admit = out["outcome"] == "CHECKED_IN" and door_is_open
    door = actor.door if actor.door is not None and not door_label else (await doors_mod.by_name(session, event.id, doors_mod.normalize(door_label)) if door_label else None)
    if scanned_at is not None and scanned_at.tzinfo is None:
        scanned_at = scanned_at.replace(tzinfo=timezone.utc)
    stmt = pg_insert(DoorTestScans.__table__).values(
        event_id=event.id, registration_id=reg.id if reg is not None else None, door_id=door.id if door is not None else None,
        door_label=(door.name if door is not None else (door_label or None)), outcome=out["outcome"], via=getattr(via, "value", str(via))[:16],
        scanned_by=actor.user_id, client_ref=client_ref, scanned_at=scanned_at, created_at=datetime.now(timezone.utc),
    ).on_conflict_do_nothing(index_elements=["event_id", "client_ref"]).returning(DoorTestScans.__table__.c.id)
    inserted = (await session.execute(stmt)).first() is not None
    await session.commit()
    return {**out, "replayed": not inserted, "test_mode": True, "test": {"would_admit": would_admit, "door_open": door_is_open}}


async def figures(session, event_id: int) -> tuple[int, Optional[datetime], Optional[datetime]]:
    """(count, first, latest) of the event's test scans."""
    n, first, last = (await session.execute(
        select(func.count(), func.min(DoorTestScans.created_at), func.max(DoorTestScans.created_at)).where(DoorTestScans.event_id == event_id)
    )).one()
    return int(n or 0), first, last
