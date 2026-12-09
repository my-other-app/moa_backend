"""Issuing certificates, and everything that follows from one existing."""
import asyncio
import hashlib
import io
import logging
import re
import zipfile
from datetime import datetime, timezone
from typing import AsyncIterator, Optional

from sqlalchemy import JSON, Text, case, cast, func, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import joinedload, selectinload

from app.api.certificate_templates.service import get_template_for_event
from app.api.certificates.models import CertificateFiles
from app.api.deliveries import service as deliveries
from app.api.deliveries.models import DeliveryKind
from app.api.events import doc_cache
from app.api.events.certificates import (
    CERTIFICATE_PREFIX,
    availability,
    certificate_context,
    certificate_job,
    certificate_style,
    current_design_version,
    number_of,
    public_url_of,
)
from app.api.events.documents import image_width, in_layout_mode, layout_png
from app.api.events.tickets import role_of
from app.api.events.models import EventRegistrationsLink, Events
from app.api.templates_audience import RegistrationRole
from app.api.templates_images import CERTIFICATE_FIELDS, embedded
from app.config import settings
from app.core.layout import pool
from app.core.storage import objects
from app.core.storage.bucket import prefix
from app.core.utils.keys import (
    CERTIFICATE_CODE,
    CERTIFICATE_PUBLIC_ID,
    TICKET_ALPHABET,
    generate_certificate_no,
    generate_certificate_public_id,
)
from app.core.utils.pdf import generate_image_bytes
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)


def _live(event_id: int) -> list:
    return [EventRegistrationsLink.event_id == event_id, EventRegistrationsLink.is_deleted == False]  # noqa: E712


def _active(event_id: int):
    return select(EventRegistrationsLink).where(*_live(event_id))


def _audience_criteria(event_id: int, audience: str, roles: list[str]) -> list:
    criteria = _live(event_id)
    if audience == "checked_in":
        return [*criteria, EventRegistrationsLink.is_attended == True]  # noqa: E712
    if audience == "roles":
        try:
            wanted = [RegistrationRole(r) for r in roles]
        except ValueError:
            raise CustomHTTPException(422, message="Pick roles from attendee, speaker and staff.", errors={"fields": {"roles": "unknown role"}})
        if not wanted:
            raise CustomHTTPException(422, message="Pick at least one role.", errors={"fields": {"roles": "Pick at least one role."}})
        return [*criteria, EventRegistrationsLink.role.in_(wanted)]
    return criteria


async def _role_styles(session, event_id: int) -> tuple[dict, dict]:
    """Each role's design as it resolves now, and the event default's."""
    default = await get_template_for_event(session, event_id)
    return {role: await get_template_for_event(session, event_id, role=role) for role in RegistrationRole}, default


async def _role_versions(session, event_id: int) -> tuple[dict, int]:
    """Each role's own design version, and the event default's.

    A role can have a design of its own (a speaker's certificate); a guest
    issued one carries that design's version, not the default's -- or every
    later save of the default would mark the speakers' certificates as out of
    date while theirs never changed."""
    styles, default = await _role_styles(session, event_id)
    return {role: current_design_version(s) for role, s in styles.items()}, current_design_version(default)


async def _role_pins(session, event_id: int) -> tuple[dict, dict]:
    """What a certificate issued now to each role keeps (doc_presets.pins), and the default's."""
    from app.api.doc_presets.pins import snapshot

    styles, default = await _role_styles(session, event_id)
    return {role: snapshot(s) for role, s in styles.items()}, snapshot(default)


def _pin_of_role(pins: dict, default: dict):
    """The pin a row's role stands for, as SQL: JSON written as its own text,
    so it reads back as the same text (`_on_other_design`)."""
    from app.api.doc_presets.pins import as_text

    return case(
        *[(EventRegistrationsLink.role == role, cast(literal(as_text(pin)), JSON)) for role, pin in pins.items()],
        else_=cast(literal(as_text(default)), JSON),
    )


def _on_other_design(pins: dict, default: dict):
    """A row whose certificate keeps another design than its role's now, as SQL."""
    from app.api.doc_presets.pins import as_text

    current = case(
        *[(EventRegistrationsLink.role == role, literal(as_text(pin))) for role, pin in pins.items()],
        else_=literal(as_text(default)),
    )
    return func.coalesce(cast(EventRegistrationsLink.certificate_design, Text), "") != current


def _version_of_role(versions: dict, default: int):
    """The design version a row's role stands for, as SQL."""
    return case(
        *[(EventRegistrationsLink.role == role, version) for role, version in versions.items()],
        else_=default,
    )


async def _count(session, *criteria) -> int:
    return await session.scalar(select(func.count()).select_from(EventRegistrationsLink).where(*criteria)) or 0


async def issue_preview(session, event: Events, audience: str, roles: list[str]) -> dict:
    criteria = _audience_criteria(event.id, audience, roles)
    versions, default = await _role_versions(session, event.id)
    issued_c = EventRegistrationsLink.certificate_issued_at.isnot(None)
    eligible = await _count(session, *criteria)
    issued = await _count(session, *criteria, issued_c)
    outdated = await _count(
        session, *criteria, issued_c, EventRegistrationsLink.certificate_revoked_at.is_(None),
        func.coalesce(EventRegistrationsLink.certificate_design_version, 0) < _version_of_role(versions, default),
    )
    return {"eligible": eligible, "already_issued": issued, "to_issue": eligible - issued, "outdated": outdated}


async def issue(session, event: Events, audience: str, roles: list[str], *, registration_ids: Optional[list] = None) -> dict:
    """Everyone in the audience who has none gets one, numbered and dated
    now; the ones issued with an older design are marked as refreshed. A
    guest is never issued twice, and a revoked one stays revoked.

    Two UPDATEs in the database, not a loop over every registration loaded
    as an object: an event of five thousand guests was five thousand rows
    read, changed and flushed one by one. Each row is stamped with its own
    role's design version (`_role_versions`).

    `registration_ids`: only these of the audience (the Integrations API's
    issue to named registrations, app/api/partner)."""
    criteria = _audience_criteria(event.id, audience, roles)
    if registration_ids is not None:
        criteria = [*criteria, EventRegistrationsLink.id.in_(list(registration_ids))]
    versions, default = await _role_versions(session, event.id)
    version = _version_of_role(versions, default)
    # Each keeps the design it is issued with (contract §6).
    pins, default_pin = await _role_pins(session, event.id)
    now = datetime.now(timezone.utc)
    total = await _count(session, *criteria)
    issued_ids = list((await session.execute(
        update(EventRegistrationsLink)
        .where(*criteria, EventRegistrationsLink.certificate_issued_at.is_(None))
        .values(certificate_issued_at=now, certificate_design_version=version, certificate_design=_pin_of_role(pins, default_pin))
        .returning(EventRegistrationsLink.id)
        .execution_options(synchronize_session="fetch")
    )).scalars())
    issued = len(issued_ids)
    await give_public_ids(session, criteria)
    # One certificate.issued each (app/api/webhooks_out); refreshed ones were issued before.
    from app.api.webhooks_out import signals as webhooks

    await webhooks.certificates_issued(session, event, issued_ids)
    refreshed = (await session.execute(
        update(EventRegistrationsLink)
        .where(
            *criteria,
            EventRegistrationsLink.certificate_issued_at.isnot(None),
            EventRegistrationsLink.certificate_revoked_at.is_(None),
            func.coalesce(EventRegistrationsLink.certificate_design_version, 0) < version,
        )
        .values(certificate_design_version=version)
        .execution_options(synchronize_session="fetch")
    )).rowcount or 0
    await session.commit()
    return {"issued": issued, "refreshed": refreshed, "already_issued": total - issued - refreshed}


async def apply_current_design(session, event: Events, *, actor, request=None) -> dict:
    """The club's "Apply the current design to issued certificates": every
    certificate issued on this event, revoked or not, keeps its role's design
    as it is now. The one way an issued certificate changes design (contract
    §6). Their kept PDFs stay where they are, so a file handed out before
    still checks (file_digests); the next download draws the new one. An
    audit line says who did it. The caller has had the club confirm it."""
    from app.api.audit import service as audit

    versions, default = await _role_versions(session, event.id)
    pins, default_pin = await _role_pins(session, event.id)
    updated = (await session.execute(
        update(EventRegistrationsLink)
        .where(*_live(event.id), EventRegistrationsLink.certificate_issued_at.isnot(None))
        .values(certificate_design=_pin_of_role(pins, default_pin), certificate_design_version=_version_of_role(versions, default))
        .execution_options(synchronize_session="fetch")
    )).rowcount or 0

    def name(pin: dict) -> str:
        return pin["preset"]["id"] if pin.get("mode") == "preset" else "custom"

    designs = {"default": name(default_pin), **{role.value: name(pin) for role, pin in pins.items()}}
    await audit.record(
        session, actor=actor, action="certificates.apply_design", entity_type="event", entity_id=event.id,
        summary=f"Applied the current certificate design to {updated} issued certificate{'s' if updated != 1 else ''} of '{event.name}'",
        details={"updated": updated, "designs": designs}, request=request,
    )
    await session.commit()
    return {"updated": updated, "designs": designs}


#: Registrations given their certificate's public id (and number) per UPDATE.
_IDS_PER_UPDATE = 1000


async def give_public_ids(session, criteria: list) -> int:
    """Every issued certificate among `criteria` without a public id gets
    one, drawn here from the CSPRNG (keys.generate_certificate_public_id),
    and a number of its own if it has none. In the caller's transaction:
    an UPDATE per thousand rows from arrays, each row re-checked as still
    without one, so a second issue running at once never overwrites an id
    already handed out. Kept for good: revoking and reinstating keep it."""
    given = 0
    while True:
        rows = (await session.execute(
            select(EventRegistrationsLink.id, EventRegistrationsLink.certificate_no)
            .where(
                *criteria,
                EventRegistrationsLink.certificate_issued_at.isnot(None),
                EventRegistrationsLink.certificate_public_id.is_(None),
            )
            .order_by(EventRegistrationsLink.id)
            .limit(_IDS_PER_UPDATE)
        )).all()
        if not rows:
            return given
        ids = [str(r[0]) for r in rows]
        public_ids = [generate_certificate_public_id() for _ in rows]
        numbers = [r[1] or generate_certificate_no() for r in rows]
        done = (await session.execute(
            text(
                "UPDATE event_registrations_link AS r "
                "SET certificate_public_id = v.public_id, certificate_no = COALESCE(r.certificate_no, v.no) "
                "FROM (SELECT unnest(CAST(:ids AS uuid[])) AS id, unnest(CAST(:public_ids AS text[])) AS public_id, "
                "unnest(CAST(:numbers AS text[])) AS no) AS v "
                "WHERE r.id = v.id AND r.certificate_public_id IS NULL"
            ),
            {"ids": ids, "public_ids": public_ids, "numbers": numbers},
        )).rowcount or 0
        given += done
        # The rows written behind the ORM's back: anything this session
        # already holds reads them again, not the ids it had before.
        written = {r[0] for r in rows}
        for held in list(session.identity_map.values()):
            if isinstance(held, EventRegistrationsLink) and held.id in written:
                session.expire(held, ["certificate_public_id", "certificate_no"])
        if len(rows) < _IDS_PER_UPDATE:
            return given


async def set_revoked(session, event: Events, registration_id, revoked: bool) -> EventRegistrationsLink:
    reg = await deliveries._registration(session, event.id, registration_id)
    if reg.certificate_issued_at is None:
        raise CustomHTTPException(409, message="No certificate has been issued to this guest.")
    reg.certificate_revoked_at = datetime.now(timezone.utc) if revoked else None
    await session.commit()
    return reg


async def summary(session, event: Events) -> dict:
    """Counted in the database rather than by loading every registration."""
    live = _live(event.id)
    versions, version = await _role_versions(session, event.id)
    held = (EventRegistrationsLink.certificate_issued_at.isnot(None), EventRegistrationsLink.certificate_revoked_at.is_(None))
    issued = await _count(session, *live, *held)
    revoked = await _count(session, *live, EventRegistrationsLink.certificate_revoked_at.isnot(None))
    outdated = await _count(
        session, *live, *held,
        func.coalesce(EventRegistrationsLink.certificate_design_version, 0) < _version_of_role(versions, version),
    )
    # Issued with another design than the one their role has now: what
    # "Apply the current design to issued certificates" would change.
    pins, default_pin = await _role_pins(session, event.id)
    other_design = await _count(session, *live, EventRegistrationsLink.certificate_issued_at.isnot(None), _on_other_design(pins, default_pin))
    sends = await deliveries.summary(session, event, DeliveryKind.certificate)
    from app.api.events.certificates import locks

    after = bool(getattr(event, "certificate_after_feedback", False))
    return {
        "after_feedback": after,
        # Batch 10: none wait once the survey closed (the lock lifted).
        "waiting_feedback": await waiting_feedback(session, event) if locks(event) else 0,
        "unlocked_at": event.certificate_unlocked_at if after else None,
        "issued": issued,
        "revoked": revoked,
        "attended": await _count(session, *live, EventRegistrationsLink.is_attended == True),  # noqa: E712
        "registrations": await _count(session, *live),
        "outdated": outdated,
        "other_design": other_design,
        "design_version": version,
        # Unsent counts against those issued, not every registration.
        "channels": [{**c, "unsent": max(0, issued - (c["sent"] + c["failed"] + c["skipped"] + c["pending"]))} for c in sends["channels"]],
    }


async def waiting_feedback(session, event: Events) -> int:
    """Issued, not revoked, and the guest has not sent the feedback (batch 9)."""
    return await _count(session, *_live(event.id), EventRegistrationsLink.certificate_issued_at.isnot(None),
                        EventRegistrationsLink.certificate_revoked_at.is_(None), EventRegistrationsLink.feedback_submitted_at.is_(None))


async def set_after_feedback(session, event: Events, on: bool, *, actor, request=None) -> dict:
    """Batch 9: the club's "Certificate after feedback" switch, audited.
    Turned on, guests who already sent this event's feedback are marked as
    such first (one UPDATE over the event's responses), so none of them is
    locked out of a certificate they have earned. The caller commits."""
    from app.api.audit import service as audit
    from app.api.live.models import FeedbackResponses, FeedbackSurveys

    was = bool(event.certificate_after_feedback)
    if on and not was:
        R = EventRegistrationsLink
        await session.execute(
            update(R).where(
                R.event_id == event.id, R.feedback_submitted_at.is_(None),
                R.id == FeedbackResponses.registration_id, FeedbackResponses.survey_id == FeedbackSurveys.id,
                FeedbackSurveys.event_id == event.id,
            ).values(feedback_submitted_at=FeedbackResponses.submitted_at).execution_options(synchronize_session=False)
        )
        # Rows this session already holds are read again when next used.
        for obj in list(session.identity_map.values()):
            if isinstance(obj, R) and obj.event_id == event.id:
                session.expire(obj, ["feedback_submitted_at"])
    event.certificate_after_feedback = bool(on)
    if on and not was:
        # Batch 10: turned on again, the lock is back until the survey closes (the sweep may lift it at once).
        event.certificate_unlocked_at = None
    if was != bool(on):
        from app.api.club_ops.access import actor_of

        who = actor_of(request, actor) if request is not None else None
        await audit.record(
            session, actor=actor, action="club.event.certificate_after_feedback", entity_type="event", entity_id=event.id,
            summary=f"Certificate after feedback {'on' if on else 'off'} for {event.name}"[:255],
            details={"on": bool(on), **(who.details() if who is not None else {})}, request=request,
        )
    await session.flush()
    return settings_of_event_now(event, await waiting_feedback(session, event) if on else 0)


def settings_of_event_now(event: Events, waiting: int) -> dict:
    """The settings answer: the switch, who still waits, and when the survey
    closing lifted the lock (batch 10; null while it holds)."""
    from app.api.events.certificates import locks

    on = bool(event.certificate_after_feedback)
    return {"after_feedback": on, "waiting_feedback": waiting if locks(event) else 0,
            "unlocked_at": event.certificate_unlocked_at if on else None}


def _row(reg: EventRegistrationsLink, sends: list) -> dict:
    role = getattr(reg.role, "value", reg.role) or "attendee"
    return {
        "registration_id": reg.id,
        "ticket_id": reg.ticket_id,
        "number": number_of(reg),
        # Its public page, to share or open (by its public id).
        "certificate_url": public_url_of(reg),
        "name": reg.full_name or "",
        "email": reg.email or None,
        "role": str(role),
        "status": "revoked" if reg.certificate_revoked_at else "issued",
        "issued_at": reg.certificate_issued_at,
        "revoked_at": reg.certificate_revoked_at,
        "design_version": reg.certificate_design_version or 0,
        "deliveries": sends,
    }


def _certificate_order(sort: Optional[str], order: Optional[str]) -> tuple:
    L = EventRegistrationsLink
    column = {
        "name": func.lower(L.full_name), "number": L.certificate_no, "issued": L.certificate_issued_at,
    }.get(sort or "", L.ticket_id)
    descending = order == "desc" if order in ("asc", "desc") else sort == "issued"
    return (column.desc().nulls_last(), L.id.desc()) if descending else (column.asc().nulls_last(), L.id.asc())


#: The certificates list's orders: ticket (the default), name, number, issued.
CERTIFICATE_SORTS = ("ticket", "name", "number", "issued")


async def list_certificates(
    session, event: Events, *, status: Optional[str], search: Optional[str], page: int, page_size: int,
    sort: Optional[str] = None, order: Optional[str] = None,
) -> dict:
    q = _active(event.id).where(EventRegistrationsLink.certificate_issued_at.isnot(None))
    if status == "issued":
        q = q.where(EventRegistrationsLink.certificate_revoked_at.is_(None))
    elif status == "revoked":
        q = q.where(EventRegistrationsLink.certificate_revoked_at.isnot(None))
    if search:
        pat = f"%{search}%"
        # The organiser's own list: by name, address, the certificate's
        # number, or the guest's ticket id.
        q = q.where(
            or_(
                EventRegistrationsLink.full_name.ilike(pat),
                EventRegistrationsLink.email.ilike(pat),
                EventRegistrationsLink.certificate_no.ilike(f"%{search.strip()}%"),
                EventRegistrationsLink.ticket_id.ilike(f"%{search.strip()}%"),
            )
        )
    total = await session.scalar(select(func.count()).select_from(q.subquery())) or 0
    page = max(1, page)
    page_size = max(1, min(page_size, 200))
    regs = list(
        await session.scalars(
            q.order_by(*_certificate_order(sort, order)).limit(page_size).offset((page - 1) * page_size)
        )
    )
    sends = await deliveries.by_registration(session, event.id, DeliveryKind.certificate, [r.id for r in regs])
    return {"items": [_row(r, sends.get(r.id, [])) for r in regs], "total": total, "page": page, "page_size": page_size}


def _safe_name(s: str) -> str:
    return (re.sub(r"[^A-Za-z0-9 _.-]+", "", s or "").strip()[:60]) or "guest"


class _Sink(io.RawIOBase):
    """Where the ZIP writes: it can say how much was written, never go back.
    zipfile then writes each entry's sizes after its data (a data
    descriptor), so an entry is complete the moment it is written and can
    be sent on before the next one is drawn."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []
        self._pos = 0

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:
        data = bytes(b)
        self._chunks.append(data)
        self._pos += len(data)
        return len(data)

    def tell(self) -> int:
        return self._pos

    def drain(self) -> bytes:
        out = b"".join(self._chunks)
        self._chunks.clear()
        return out


async def bundle_jobs(session, event: Events) -> list[tuple[str, Optional[str], object]]:
    """Every issued certificate's file name, cache key and render, read from
    the database now -- so the stream that follows touches no session."""
    regs = list(
        await session.scalars(
            _active(event.id)
            .options(
                joinedload(EventRegistrationsLink.event).options(joinedload(Events.club), selectinload(Events.cohost_clubs)),
                joinedload(EventRegistrationsLink.user),
            )
            .where(
                EventRegistrationsLink.certificate_issued_at.isnot(None),
                EventRegistrationsLink.certificate_revoked_at.is_(None),
            )
            .order_by(EventRegistrationsLink.ticket_id)
        )
    )
    from app.api.doc_presets.pins import pinned_style

    styles: dict = {}
    jobs = []
    for reg in regs:
        role = role_of(reg)
        if role not in styles:
            styles[role] = await get_template_for_event(session, event.id, role=role)
        # The design each was issued with (contract §6).
        job = certificate_job(reg, pinned_style(styles[role], reg))
        jobs.append((f"{number_of(reg)} {_safe_name(reg.full_name)}.pdf", job.cache_key("certificate", reg.id), job.draw))
    return jobs


async def bundle_chunks(jobs: list) -> AsyncIterator[bytes]:
    """The ZIP, one certificate at a time: each is read from the bucket or
    drawn on the render pool, written, and sent before the next. The archive
    is never whole in memory, and the first bytes leave at once. Stored, not
    deflated: a PDF is compressed already."""
    sink = _Sink()
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED) as z:
        if not jobs:
            z.writestr("README.txt", "No certificates have been issued for this event yet.")
        for name, key, draw in jobs:
            z.writestr(name, await doc_cache.cached(key, draw))
            yield sink.drain()
    yield sink.drain()


async def bundle_zip(session, event: Events) -> bytes:
    """The whole ZIP as bytes (bundle_chunks, gathered)."""
    return b"".join([chunk async for chunk in bundle_chunks(await bundle_jobs(session, event))])


# ─── The public verifier ────────────────────────────────────────────────────

#: Looked for in place of a code that cannot be a number, so a malformed
#: code costs the same lookup, and gets the same answer, as one not found.
_NO_SUCH_NUMBER = "CERT-?"
#: The copies of one certificate fetched and hashed in one ask, at most.
FILES_PER_ASK = 10
#: How long listing a certificate's copies in the bucket may take.
LIST_TIMEOUT = 5.0
_FLAT_CODE = re.compile(rf"^CERT([{TICKET_ALPHABET}]{{5}})([{TICKET_ALPHABET}]{{5}})$")


def code_number(code: str) -> Optional[str]:
    """The certificate number a typed, scanned or pasted code names, upper
    case, or None when it cannot be one.

    Takes the number printed on a certificate (CERT-XXXXX-XXXXX), in any
    case, with spaces anywhere, without its dashes, or after `certificate:`.
    Never a ticket id, nor what an older certificate's QR held
    (certificate:MOA-..., its ticket id): a certificate is no way to check
    a ticket. Whatever else is never
    looked up as typed.
    """
    text = re.sub(r"\s", "", code or "")[:80]
    if text.lower().startswith("certificate:"):
        text = text[len("certificate:"):]
    found = CERTIFICATE_CODE.match(text.upper())
    if found:
        return f"{CERTIFICATE_PREFIX}-{found.group(1)}"
    # Typed without its dashes (CERT7K3QFX9PWM): the last five are the second group.
    flat = _FLAT_CODE.match(text.upper().replace("-", ""))
    return f"{CERTIFICATE_PREFIX}-{flat.group(1)}-{flat.group(2)}" if flat else None


def code_public_id(code: str) -> Optional[str]:
    """The public id a certificate's link carries, as it is (case matters),
    or None when `code` cannot be one."""
    text = (code or "").strip()
    return text if CERTIFICATE_PUBLIC_ID.match(text) else None


def _with_event():
    return (
        joinedload(EventRegistrationsLink.event).joinedload(Events.club),
        joinedload(EventRegistrationsLink.event).selectinload(Events.cohost_clubs),
    )


async def certificate_by_number(session, number: Optional[str]) -> Optional[EventRegistrationsLink]:
    """The live registration whose certificate has this number, with its
    event and club, off uq_registrations_certificate_no. A number is only
    ever a certificate's own: no ticket id answers."""
    return await session.scalar(
        select(EventRegistrationsLink)
        .options(*_with_event())
        .where(
            EventRegistrationsLink.is_deleted == False,  # noqa: E712
            EventRegistrationsLink.certificate_no == (number or _NO_SUCH_NUMBER),
        )
        .limit(1)
    )


async def certificate_by_public_id(session, public_id: Optional[str]) -> Optional[EventRegistrationsLink]:
    """The live registration whose certificate has this public id, off
    uq_registrations_certificate_public_id."""
    if not public_id:
        return None
    return await session.scalar(
        select(EventRegistrationsLink)
        .options(*_with_event())
        .where(
            EventRegistrationsLink.is_deleted == False,  # noqa: E712
            EventRegistrationsLink.certificate_public_id == public_id,
        )
        .limit(1)
    )


async def certificate_by_code(session, code: str) -> Optional[EventRegistrationsLink]:
    """The registration a verifier's code names: the certificate's public id
    (its link), or its printed number. One probe of one unique index either
    way; a code that is neither costs the number's probe, so a malformed one
    takes as long, and is answered the same, as one not found."""
    public_id = code_public_id(code)
    if public_id is not None:
        return await certificate_by_public_id(session, public_id)
    return await certificate_by_number(session, code_number(code))


async def held_certificate(session, code: str) -> Optional[EventRegistrationsLink]:
    """The registration holding a valid certificate under this code, or None."""
    reg = await certificate_by_code(session, code)
    return reg if reg is not None and availability(reg).available else None


def _club_facts(event) -> dict:
    club = getattr(event, "club", None)
    return {
        "org_name": club.name if club is not None else None,
        # The club's page on the site, only while the public may see it.
        "org_slug": club.slug if club is not None and club.listed and not club.is_deleted else None,
    }


async def verify(session, code: str) -> dict:
    """Public. Whether the certificate is genuine and still valid, whose,
    for what, from whom and when -- nothing more. A revoked one says which
    event and club took it back, not whose it was. By the certificate's
    number or its public id; never by a ticket id."""
    reg = await certificate_by_code(session, code)
    if reg is None:
        return {"valid": False, "reason": "not_found"}
    held = availability(reg)
    if held.reason == "revoked":
        return {"valid": False, "reason": "revoked", "number": number_of(reg), "event_name": reg.event.name, **_club_facts(reg.event)}
    if not held.available:
        return {"valid": False, "reason": "not_found"}
    return {
        "valid": True,
        "reason": "ok",
        "number": number_of(reg),
        "attendee_name": reg.full_name,
        "event_name": reg.event.name,
        **_club_facts(reg.event),
        # A valid certificate was issued, so it is always dated: nothing
        # falls back to the check-in any more (events.certificates.availability).
        "issued_at": reg.certificate_issued_at,
    }


async def preview_png(session, reg: EventRegistrationsLink) -> bytes:
    """The certificate as a PNG: the render the app previews
    (GET /verify/certificates/{code}/image), same design, same engine.

    The design is read, then the transaction ends: no connection is held
    while it is drawn. The wait is bounded (pool.picture): pool.RenderBusy
    when the renders are too busy."""
    style = await certificate_style(session, reg)
    await session.commit()

    async def render() -> bytes:
        nonlocal style
        job = certificate_job(reg, style)
        if job.preset:
            from app.api.doc_presets.config import classic
            from app.api.doc_presets.jobs import png_of

            pdf = await doc_cache.cached(job.cache_key("certificate", reg.id), job.draw)
            if not job.state.get("fallback"):
                return await png_of(job, pdf)
            # The render service could not draw it (D9): the classic certificate's own picture.
            style = classic(style)
            job = certificate_job(reg, style)
        if in_layout_mode(style):
            pdf = await doc_cache.cached(job.cache_key("certificate", reg.id), job.draw)
            return await pool.run(layout_png, style, pdf)
        context = certificate_context(reg, style)
        width = image_width(context["style"], default=1400)

        def draw() -> bytes:
            inline, _ = embedded(context["style"], fields=CERTIFICATE_FIELDS)
            return generate_image_bytes(template_path="events/certificate.html", context={**context, "style": inline}, width=width).getvalue()

        return await pool.run(draw)

    return await pool.picture(render)


async def file_digests(session, reg: EventRegistrationsLink) -> list[str]:
    """The SHA-256 of every copy of this certificate that was handed out.

    Each copy is the PDF kept under docs/certificate/{registration}/ (a
    download, an email, the bundle all hand out the one kept there; a
    redesign keeps another). What is already hashed is read from
    certificate_files; a copy kept since is fetched and hashed now, and
    remembered. With the cache off, or the bucket not answering, it is what
    was hashed before: an empty list means no file can be checked.
    """
    rows = (await session.scalars(select(CertificateFiles).where(CertificateFiles.registration_id == reg.id))).all()
    known = {row.key: row.sha256 for row in rows}
    if settings.RENDER_DOC_CACHE:
        base = prefix("docs", "certificate", str(reg.id))
        try:
            keys = await asyncio.wait_for(asyncio.to_thread(objects.list_keys, base), timeout=LIST_TIMEOUT)
        except Exception:  # noqa: BLE001 - the check is a courtesy; the verification stands without it
            logger.warning("the kept copies of certificate %s could not be listed", reg.id, exc_info=True)
            keys = []
        fresh = [k for k in keys if k not in known and k.endswith(".pdf")][:FILES_PER_ASK]
        added = False
        for key in fresh:
            try:
                data = await asyncio.to_thread(objects.fetch, key, quiet_if_missing=True)
            except Exception:  # noqa: BLE001
                logger.warning("a kept copy of certificate %s could not be read", reg.id, exc_info=True)
                data = None
            if not data:
                continue
            digest = hashlib.sha256(data).hexdigest()
            await session.execute(
                pg_insert(CertificateFiles)
                .values(registration_id=reg.id, key=key, sha256=digest, size=len(data))
                .on_conflict_do_nothing()
            )
            known[key] = digest
            added = True
        if added:
            await session.commit()
    return sorted(set(known.values()))
