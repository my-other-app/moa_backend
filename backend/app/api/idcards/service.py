"""ID cards: the design, each guest's card, batches, and the rule for a
second card."""
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PG_UUID
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from app.api.checkins.gate_auth import GateActor
from app.api.events.documents import layout_values, render_layout_document, render_layout_pages, in_layout_mode
from app.api.events.models import EventRegistrationsLink, Events
from app.api.events.tickets import design_version_of, poster_url, role_of
from app.api.idcards.models import BadgeTemplates, PrintJobs, PrintSource, ReprintPolicy
from app.api.templates_audience import RegistrationRole
from app.api.templates_resolve import resolve_template
from app.core.layout import pool
from app.core.layout.model import TicketLayoutFields, dump
from app.core.layout.starters import badge_starter
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

PREPRINTED_LAYERS = ("background", "role_band", "org_logo", "event_name", "ticket_type")
PREPRINTED_META = {
    "background": {"label": "Card background", "note": "The base colour or full-bleed brand panel."},
    "role_band": {"label": "Role band", "note": "The coloured band behind the role."},
    "org_logo": {"label": "Club logo", "note": "The logo block at the top of the card."},
    "event_name": {"label": "Event name", "note": "The event line above the photo."},
    "ticket_type": {"label": "Role", "note": "Only if you buy separate blanks per role — VIP cards with “VIP” already on them."},
}
REPRINT_META = {
    "anyone": {"label": "Anyone", "note": "A second card prints from any door, whenever a guest asks."},
    "organiser": {"label": "The organiser only", "note": "A door prints each guest's first card; another needs someone running the event."},
    "never": {"label": "Never", "note": "One card per guest. The organiser can still override for the one that was lost."},
}


def badge_default_config() -> dict:
    """The custom card a design starts from: the CR80 card (card_cr80), as a
    layered design."""
    s = badge_starter("card_cr80")
    return {"accent_color": "#1db9a0", "secondary_text_color": "#aaaaaa", "layout": {**dump(TicketLayoutFields(canvas=s["canvas"], layers=s["layers"], page=s["page"])), "version": 0}}


def badge_system_default() -> dict:
    """What a card is when nothing is saved: the designer's default (D7,
    the black-and-white 4 x 6 in thermal card), the CR80 card beside it as
    the custom design."""
    from app.api.doc_presets.config import with_default

    return with_default(badge_default_config(), "badge")


async def badge_style(session, event: Events, role: Optional[RegistrationRole]) -> dict:
    from app.api.doc_presets.config import preset_of

    template = await resolve_template(session, BadgeTemplates, event_id=event.id, club_id=event.club_id, role=role)
    if template is None:
        return badge_system_default()
    style = dict(template.config or {})
    if preset_of(style) is None and not in_layout_mode(style):
        style = {**badge_default_config(), **{k: v for k, v in style.items() if k != "layout"}}
    return style


def _door_of(actor: GateActor, door: Optional[str]) -> Optional[str]:
    """Where a card prints, for a design's kiosk_id: the kiosk, else the door."""
    if actor.kind == "kiosk":
        return actor.name or door
    return door or (actor.door.name if actor.door is not None else None)


#: How a card is drawn: one of the designer's designs, a v2 layout (both by
#: the render service), or the v1 canvas (reportlab, on the render pool).
PRESET, LAYOUT_V2, LAYOUT_V1 = "preset", "v2", "v1"


def drawn_by(style: dict) -> str:
    from app.api.doc_presets.config import layout_v2_of, preset_of

    if preset_of(style) is not None:
        return PRESET
    return LAYOUT_V2 if layout_v2_of(style) is not None else LAYOUT_V1


async def _preset_pdf(session, pages: list[dict], *, v2: bool = False) -> bytes:
    """Cards made from the designer's designs or a v2 layout. The render
    service down (D9), nothing is printed: 503, and whatever this request
    claimed is let go."""
    from app.api.doc_presets import engine, jobs, layouts

    try:
        return await (layouts.pages_pdf(pages) if v2 else jobs.preset_pages_pdf(pages))
    except engine.Unavailable as exc:
        engine.unavailable("badge", exc)
    except ValueError as exc:
        # A's DesignError: the design must print something this guest has
        # none of (a last name, a role). Not an outage: say what is missing.
        await session.rollback()
        raise CustomHTTPException(422, message=f"This card design cannot be printed for this guest: {exc}", error_code="DESIGN_INCOMPLETE")
    except Exception:  # noqa: BLE001 - a card that cannot be drawn is not printed
        logger.exception("an ID card design could not be drawn")
    await session.rollback()
    raise CustomHTTPException(503, message=engine.BADGE_UNAVAILABLE, error_code="RENDER_UNAVAILABLE")


def may_print_again(policy: ReprintPolicy, printed_at, by_organiser: bool, override: bool = False) -> tuple[bool, str]:
    """The first card is never refused; the rule turns on `printed_at`."""
    if not printed_at or policy is ReprintPolicy.anyone:
        return True, ""
    if by_organiser and override:
        return True, ""
    if policy is ReprintPolicy.organiser and by_organiser:
        return True, ""
    return False, (
        "Their card has already printed, and this event does not reprint ID cards."
        if policy is ReprintPolicy.never
        else "Their card has already printed. On this event only someone running it can print another."
    )


def skip_preprinted_for(event: Events, style: dict) -> bool:
    layout = style.get("layout") or {}
    return bool(event.preprinted_carries) or any(l.get("preprinted") for l in layout.get("layers") or []) or bool((layout.get("canvas") or {}).get("templatePreprinted"))


def card_args(event: Events, reg: EventRegistrationsLink, style: dict, *, for_print: bool) -> dict:
    """What one card's render needs, read from the rows here, on the loop;
    the drawing then touches no database (app.core.layout.pool)."""
    return dict(
        style=style, values=layout_values(reg, event, "badge"), qr_value=reg.ticket_id,
        title=f"ID card {reg.ticket_id}", event_icon_url=poster_url(event),
        skip_preprinted=for_print and skip_preprinted_for(event, style), club=getattr(event, "club", None),
    )


def _person():
    """The guest's account with its profile and organisation: a card prints
    their organisation and their photo (doc_presets.values.subject_of). The
    organisation used to be on a card only when something else had loaded
    the profile."""
    from app.api.users.models import UserProfiles, Users

    return (
        joinedload(EventRegistrationsLink.user).joinedload(Users.profile).joinedload(UserProfiles.org),
        # Their live QR code, for a badge's Personal QR layer (profiles-networking).
        joinedload(EventRegistrationsLink.user).selectinload(Users.active_profile_code),
    )


async def registration_of(session, event: Events, registration_id) -> EventRegistrationsLink:
    reg = await session.scalar(
        select(EventRegistrationsLink)
        .options(joinedload(EventRegistrationsLink.event).joinedload(Events.club), joinedload(EventRegistrationsLink.event).selectinload(Events.cohost_clubs), *_person())
        .where(EventRegistrationsLink.id == registration_id, EventRegistrationsLink.event_id == event.id, EventRegistrationsLink.is_deleted == False)
    )
    if reg is None:
        raise CustomHTTPException(404, message="Registration not found")
    from app.api.games import card_values

    await card_values.prime(session, event, [reg])
    return reg


async def card_pdf(session, event: Events, registration_id, *, actor: GateActor, source: PrintSource, record: bool, override: bool = False, door: Optional[str] = None) -> bytes:
    """One guest's card. Recording it is what turns the reprint rule on
    for next time, so a preview (`record=False`) never counts."""
    # Every way a card is printed comes through here (the console, the
    # attendees page, a kiosk): badge printing is the club's plan's.
    from app.api.subscriptions import gates

    await gates.require_feature(session, event.club_id, "badges", actor=actor.user, event=event)
    reg = await registration_of(session, event, registration_id)
    policy = event.reprint_policy or ReprintPolicy.anyone
    printed_before = reg.badge_printed_at
    claimed = None
    if record:
        ok, why = may_print_again(policy, printed_before, actor.full, override)
        if not ok:
            raise CustomHTTPException(403, message=why, error_code="REPRINT_REFUSED")
        # The claim, before anything is drawn: two doors printing the same
        # guest at once under a one-card rule both read "not printed", so
        # the rule is the UPDATE's own condition and only one gets the row.
        claimed = await claim_print(session, reg.id, first_only=not may_print_again(policy, datetime.now(timezone.utc), actor.full, override)[0])
        if claimed is None:
            _, why = may_print_again(policy, datetime.now(timezone.utc), actor.full, override)
            raise CustomHTTPException(403, message=why, error_code="REPRINT_REFUSED")
        set_committed_value(reg, "badge_printed_at", claimed)
    style = await badge_style(session, event, role_of(reg))
    # Everything the card needs is read, and the claim is kept: commit
    # before drawing. The render can take seconds (up to a minute when the
    # render service is queued), and until now it held a pooled connection
    # idle in a transaction and the guest's row locked against the phone
    # capture at the same door, a walk-up payment or an edit. A second door
    # printing meanwhile sees the claim and is refused as before.
    await session.commit()
    try:
        pdf = await _draw_card(session, event, reg, style, actor=actor, door=door, record=record)
    except BaseException:
        if claimed is not None:
            await _let_go(session, reg.id, claimed, printed_before)
        raise
    if record:
        overrode = bool(printed_before) and override and actor.full and policy is not ReprintPolicy.anyone
        session.add(PrintJobs(id=uuid.uuid4(), event_id=event.id, registration_id=reg.id, source=source, door_label=door or (actor.door.name if actor.door else None), requested_by=actor.user_id, cards=1, design_version=design_version_of(style), overrode=overrode))
        await session.commit()
    return pdf


async def _draw_card(session, event: Events, reg: EventRegistrationsLink, style: dict, *, actor: GateActor, door: Optional[str], record: bool) -> bytes:
    """One card's PDF, from rows already read; no query runs here."""
    how = drawn_by(style)
    printed_at = datetime.now(timezone.utc) if record else None
    if how == PRESET:
        from app.api.doc_presets.jobs import card_page

        return await _preset_pdf(session, [card_page(event, reg, style, door=_door_of(actor, door), printed_at=printed_at)])
    if how == LAYOUT_V2:
        from app.api.doc_presets import layouts

        page = layouts.card_page(event, reg, style, door=_door_of(actor, door), printed_at=printed_at, skip_preprinted=record and skip_preprinted_for(event, style))
        return await _preset_pdf(session, [page], v2=True)
    # Drawn on the render pool, off the event loop.
    return await pool.run(render_layout_document, **card_args(event, reg, style, for_print=record))


async def _let_go(session, registration_id, claimed, before) -> None:
    """A card that was claimed but not drawn: the guest's printed time goes
    back to what it was, unless another print has claimed it since (the
    UPDATE's own condition), so a failed render never uses up their card."""
    table = EventRegistrationsLink.__table__
    try:
        await session.rollback()
        await session.execute(
            update(table).where(table.c.id == registration_id, table.c.badge_printed_at == claimed).values(badge_printed_at=before)
        )
        await session.commit()
    except Exception:  # noqa: BLE001 - the render's own error is the one to report
        await session.rollback()
        logger.exception("the print claim on registration %s could not be let go", registration_id)


async def claim_print(session, registration_id, *, first_only: bool):
    """Mark the card printed now. With `first_only` (the rule allows this
    person a first card and no other), only while nothing has printed:
    UPDATE ... WHERE badge_printed_at IS NULL. The new time, or None when
    another print got there first. The row stays held until the commit,
    which card_pdf makes before drawing."""
    table = EventRegistrationsLink.__table__
    stmt = update(table).where(table.c.id == registration_id).values(badge_printed_at=func.now()).returning(table.c.badge_printed_at)
    if first_only:
        stmt = stmt.where(table.c.badge_printed_at.is_(None))
    row = (await session.execute(stmt)).first()
    return row[0] if row else None


def _active(event_id: int):
    return select(EventRegistrationsLink).options(joinedload(EventRegistrationsLink.event).joinedload(Events.club), joinedload(EventRegistrationsLink.event).selectinload(Events.cohost_clubs), *_person()).where(EventRegistrationsLink.event_id == event_id, EventRegistrationsLink.is_deleted == False, EventRegistrationsLink.ticket_revoked_at.is_(None))


async def batch_targets(session, event: Events, *, scope: str, role: Optional[str]) -> list[EventRegistrationsLink]:
    q = _active(event.id)
    if scope == "not_printed" or (event.reprint_policy is ReprintPolicy.never and scope != "all"):
        q = q.where(EventRegistrationsLink.badge_printed_at.is_(None))
    if role:
        q = q.where(EventRegistrationsLink.role == RegistrationRole(role))
    regs = list(await session.scalars(q.order_by(EventRegistrationsLink.full_name)))
    from app.api.games import card_values

    await card_values.prime(session, event, regs)
    return regs


async def batch_pdf(session, event: Events, *, scope: str, role: Optional[str], record: bool, actor: GateActor) -> tuple[bytes, int]:
    """Every card in one PDF, a page each, so it prints on a card printer
    through the desk machine or at a print shop."""
    from app.api.subscriptions import gates

    await gates.require_feature(session, event.club_id, "badges", actor=actor.user, event=event)
    regs = await batch_targets(session, event, scope=scope, role=role)
    if not regs:
        # An empty batch is still a PDF, so the download says so rather than failing.
        from app.core.layout.renderer import blank_page_pdf

        return blank_page_pdf("No cards to print."), 0
    # Every row read here, on the loop; then one document of a page per card:
    # the v1 canvases drawn on the render pool (it used to be a PDF per card,
    # merged by pdfium), the designer's designs and v2 layouts by the render
    # service, a run of them a call. A batch printing several is joined in
    # its order.
    from app.api.doc_presets import layouts
    from app.api.doc_presets.jobs import card_page

    styles: dict = {}
    runs: list[tuple[str, list]] = []
    for reg in regs:
        key = role_of(reg)
        if key not in styles:
            styles[key] = await badge_style(session, event, key)
        how = drawn_by(styles[key])
        if how == PRESET:
            page = card_page(event, reg, styles[key])
        elif how == LAYOUT_V2:
            page = layouts.card_page(event, reg, styles[key], skip_preprinted=record and skip_preprinted_for(event, styles[key]))
        else:
            page = card_args(event, reg, styles[key], for_print=record)
        if runs and runs[-1][0] == how:
            runs[-1][1].append(page)
        else:
            runs.append((how, [page]))
    ids = [reg.id for reg in regs]
    title = f"{event.name} · ID cards"
    # Every row is read: end the transaction before the drawing, which for a
    # few hundred cards takes minutes. It used to stay open all that time,
    # holding a connection and a snapshot that kept vacuum off the busiest
    # tables of the day.
    await session.commit()
    parts = []
    for how, pages in runs:
        if how == LAYOUT_V1:
            parts.append(await pool.run(render_layout_pages, pages, title=title))
        else:
            parts.append(await _preset_pdf(session, pages, v2=how == LAYOUT_V2))
    if len(parts) == 1:
        pdf = parts[0]
    else:
        from app.api.doc_presets.engine import join_pdfs

        pdf = await pool.run(join_pdfs, parts)
    if record:
        # Then one short transaction: the job, and every card marked printed in one statement.
        version = max((design_version_of(s) for s in styles.values()), default=0)
        session.add(PrintJobs(id=uuid.uuid4(), event_id=event.id, registration_id=None, source=PrintSource.batch, requested_by=actor.user_id, cards=len(regs), design_version=version))
        table = EventRegistrationsLink.__table__
        await session.execute(
            update(table).where(table.c.id == sa.any_(sa.literal(ids, ARRAY(PG_UUID(as_uuid=True))))).values(badge_printed_at=func.now())
        )
        await session.commit()
    return pdf, len(regs)


def settings_of(event: Events) -> dict:
    return {
        "reprint_policy": (event.reprint_policy or ReprintPolicy.anyone).value,
        "auto_print_badges": bool(event.auto_print_badges),
        "preprinted_carries": list(event.preprinted_carries or []),
    }


async def update_settings(session, event: Events, body) -> dict:
    changes = body.model_dump(exclude_unset=True)
    if changes.get("reprint_policy") is not None:
        event.reprint_policy = ReprintPolicy(changes["reprint_policy"])
    if changes.get("auto_print_badges") is not None:
        event.auto_print_badges = bool(changes["auto_print_badges"])
    if changes.get("preprinted_carries") is not None:
        unknown = [x for x in changes["preprinted_carries"] if x not in PREPRINTED_LAYERS]
        if unknown:
            raise CustomHTTPException(422, message=f"Not a part of a card: {', '.join(unknown)}", errors={"fields": {"preprinted_carries": "unknown layer"}})
        event.preprinted_carries = list(dict.fromkeys(changes["preprinted_carries"]))
    await session.commit()
    return settings_of(event)


async def summary(session, event: Events) -> dict:
    """Counted by the database, a row per role: it used to read every
    registration of the event, twice."""
    rows = (
        await session.execute(
            select(EventRegistrationsLink.role, func.count(), func.count(EventRegistrationsLink.badge_printed_at))
            .where(EventRegistrationsLink.event_id == event.id, EventRegistrationsLink.is_deleted == False, EventRegistrationsLink.ticket_revoked_at.is_(None))
            .group_by(EventRegistrationsLink.role)
        )
    ).all()
    by_role: dict = {}
    for role, registered, printed in rows:
        r = getattr(role, "value", role) or "attendee"
        d = by_role.setdefault(r, {"role": r, "registered": 0, "printed": 0})
        d["registered"] += int(registered)
        d["printed"] += int(printed)
    style = await badge_style(session, event, None)
    jobs = await session.scalar(select(func.count()).select_from(PrintJobs).where(PrintJobs.event_id == event.id)) or 0
    return {
        "registered": sum(d["registered"] for d in by_role.values()),
        "printed": sum(d["printed"] for d in by_role.values()),
        "by_role": sorted(by_role.values(), key=lambda d: d["role"]),
        "design_version": design_version_of(style),
        "jobs": jobs,
        "settings": settings_of(event),
        "preprinted_layers": [{"key": k, **v} for k, v in PREPRINTED_META.items()],
        "reprint_policies": [{"key": k, **v} for k, v in REPRINT_META.items()],
    }


async def recent_jobs(session, event: Events, limit: int = 50, offset: int = 0, source: Optional[str] = None, failed: Optional[bool] = None) -> list[dict]:
    """Cards put out, newest first, a page at a time (ix_print_jobs_event_created)."""
    q = (
        select(PrintJobs, EventRegistrationsLink.full_name)
        .outerjoin(EventRegistrationsLink, EventRegistrationsLink.id == PrintJobs.registration_id)
        .where(PrintJobs.event_id == event.id)
    )
    if source:
        q = q.where(PrintJobs.source == PrintSource(source))
    if failed is not None:
        q = q.where(PrintJobs.error.isnot(None) if failed else PrintJobs.error.is_(None))
    rows = (await session.execute(q.order_by(PrintJobs.created_at.desc(), PrintJobs.id.desc()).offset(offset).limit(limit))).all()
    return [
        {"id": j.id, "source": j.source.value, "door": j.door_label, "cards": j.cards, "guest": name, "design_version": j.design_version, "overrode": j.overrode, "error": j.error, "created_at": j.created_at}
        for j, name in rows
    ]


async def jobs_summary(session, event: Events) -> dict:
    """The event's card jobs in figures, as SQL aggregates: how many jobs and
    cards, how many failed or overrode the reprint rule, and by source."""
    J = PrintJobs
    total, cards, failed, overrode = (await session.execute(
        select(func.count(), func.coalesce(func.sum(J.cards), 0), func.count().filter(J.error.isnot(None)), func.count().filter(J.overrode == True))  # noqa: E712
        .where(J.event_id == event.id)
    )).one()
    by = (await session.execute(
        select(J.source, func.count(), func.coalesce(func.sum(J.cards), 0)).where(J.event_id == event.id).group_by(J.source)
    )).all()
    return {
        "jobs": int(total), "cards": int(cards), "failed": int(failed), "overrode": int(overrode),
        "by_source": {src.value: {"jobs": int(n), "cards": int(c)} for src, n, c in by},
    }


def badge_for_scan(event: Events, reg: EventRegistrationsLink, actor: GateActor, *, admitted: bool) -> dict:
    """What the console should do about a card after a scan."""
    policy = event.reprint_policy or ReprintPolicy.anyone
    may, _ = may_print_again(policy, reg.badge_printed_at, actor.full)
    return {
        "auto": bool(event.auto_print_badges) and admitted and may and not reg.badge_printed_at,
        "may_print": may,
        "printed_at": reg.badge_printed_at,
        "policy": policy.value,
    }
