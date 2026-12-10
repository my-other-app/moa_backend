"""The certificate sample preview (batch 12, Figma F9.3).

The Issue screen shows the event's chosen certificate design filled in for
a sample guest -- a name, the QR and a serial like "GH-0001" -- before
anything is issued, and says how long issuing will take.

**What is drawn.** The design the event's default certificate resolves to
(event, then club, then system: templates_resolve), by the engine that
prints the real ones:

- one of the designer's designs (a preset) or a v2 layout: the render
  service (moa-render, Gotenberg's Chromium: core.doc_designs.render), as
  the editor's exact preview draws it;
- a v1 canvas: the layout renderer;
- the HTML template: wkhtmltoimage.

The sample guest is the editor's ("Aisha Rahman"); the serial is the club's
initials and 0001 (SERIAL_START), and the QR opens the public verifier for it
(it says "not found", which is right for a sample).

**Cached by design version.** The PNG is kept in the bucket under
`samples/certificate/{event}/{design version}-{fingerprint}.png`, beside a
small `.json` with when it was made and how long the render took. The
fingerprint covers the whole design and every value printed (event name,
date, club), so an edit to any of them draws a new one, and asking again
without one is a bucket read. A failed render is never kept.

**Estimate.** "Takes about N minutes": the guests it would go to (those
checked in, else everyone registered) times the seconds this render took
(clamped to MIN..MAX_SECONDS, since one render is a noisy measure), over the
RENDER_THREADS drawing at once.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import math
import re
import time
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select

from app.api.certificate_templates.service import get_template_for_event
from app.api.events import doc_cache
from app.api.events.models import EventRegistrationsLink, Events
from app.config import settings
from app.core.public_urls import site_url
from app.core.storage import objects
from app.core.storage.bucket import prefix
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

SAMPLE_NAME = "Aisha Rahman"
SERIAL_START = 1
#: Seconds one certificate is taken to draw, at least and at most.
MIN_SECONDS = 0.5
MAX_SECONDS = 10.0
#: How long the image link works.
URL_SECONDS = 3600
_WORD = re.compile(r"[A-Za-z0-9]+")


def serial_for(club_name: Optional[str]) -> str:
    """The club's initials (two letters, from its first two words; "MO"
    without a name) and the first number: "GDG Hyderabad" -> "GH-0001"."""
    words = _WORD.findall(club_name or "")
    initials = "".join(w[0] for w in words[:2]).upper()
    if len(initials) < 2:
        initials = (words[0][:2].upper() if words else "") or "MO"
        initials = initials if len(initials) == 2 else (initials + "O")[:2]
    return f"{initials}-{SERIAL_START:04d}"


def _keys(event_id: int, version: int, print_: str) -> tuple[str, str]:
    base = f"{prefix('samples', 'certificate', str(event_id))}{int(version or 0)}-{print_}"
    return f"{base}.png", f"{base}.json"


async def _guests(session, event: Events) -> tuple[int, str]:
    live = (EventRegistrationsLink.event_id == event.id, EventRegistrationsLink.is_deleted == False)  # noqa: E712
    attended = await session.scalar(select(func.count()).select_from(EventRegistrationsLink).where(*live, EventRegistrationsLink.is_attended == True)) or 0  # noqa: E712
    if attended:
        return int(attended), "attended"
    return int(await session.scalar(select(func.count()).select_from(EventRegistrationsLink).where(*live)) or 0), "registered"


def estimate(guests: int, render_seconds: float) -> dict:
    """{minutes, per_minute, text}: how long issuing to `guests` takes."""
    each = min(MAX_SECONDS, max(MIN_SECONDS, float(render_seconds or 0)))
    lanes = max(1, int(settings.RENDER_THREADS or 1))
    per_minute = max(1, int(60 * lanes / each))
    minutes = max(1, math.ceil(guests / per_minute)) if guests else 0
    text = "Takes under a minute" if minutes <= 1 else f"Takes about {minutes} minutes"
    return {"minutes": minutes, "per_minute": per_minute, "text": text}


def _subject(event, serial: str):
    from app.api.doc_presets import values as preset_values

    return dataclasses.replace(preset_values.sample_subject(event, "certificate", "attendee"), full_name=SAMPLE_NAME, certificate_no=serial)


async def _draw(event, style: dict, serial: str) -> bytes:
    """The sample, as a PNG, by the engine the design prints with."""
    from app.api.doc_presets import engine as preset_engine
    from app.api.doc_presets import jobs as preset_jobs
    from app.api.doc_presets import layouts
    from app.api.doc_presets.config import layout_v2_of, preset_of
    from app.api.events.documents import in_layout_mode, layout_png, layout_sample_values, render_layout_document
    from app.core.layout import pool
    from app.core.layout.renderer import pdf_to_png

    preset = preset_of(style)
    if preset is not None:
        mapped = preset_jobs.mapped_for("certificate", event, _subject(event, serial), style, preset)
        values, _ = await asyncio.to_thread(preset_jobs.materialise, mapped, event_id=event.id)
        html = await asyncio.to_thread(preset_engine.fill, preset, values)
        pdf = await preset_engine.pdf(html)
        return await pool.run(pdf_to_png, pdf, width_px=preset_engine.png_width(preset["id"]))
    layout = layout_v2_of(style)
    if layout is not None:
        _, png = await layouts.preview("certificate", event, style, layout, _subject(event, serial), "png")
        return png
    qr = site_url(f"/verify/{serial}")
    if in_layout_mode(style):
        values = layout_sample_values(event, "certificate")
        first, _, last = SAMPLE_NAME.partition(" ")
        values.update(attendee_name=SAMPLE_NAME, first_name=first, last_name=last, certificate_no=serial, ticket_code=serial)

        def draw_layout() -> bytes:
            pdf = render_layout_document(style, values, qr, title="certificate sample", club=getattr(event, "club", None))
            return layout_png(style, pdf)

        return await pool.run(draw_layout)
    return await pool.run(_classic_png, event, style, serial, qr)


def _classic_png(event, style: dict, serial: str, qr: str) -> bytes:
    from app.api.events.documents import apply_layers, image_width, qr_data_url, qr_png_base64, sample_values
    from app.api.templates_images import CERTIFICATE_FIELDS, embedded
    from app.core.utils.pdf import generate_image_bytes

    values = {**sample_values(event, "certificate"), "name": SAMPLE_NAME, "certificate_id": serial, "ticket_code": serial}
    styled = apply_layers(style, values)
    payload = {
        "ticket_id": serial, "certificate_no": serial, "participant_name": SAMPLE_NAME,
        "event_name": values["event_name"], "event_date": values["event_date"], "organizer_name": values["club_name"],
        "qr_code": qr_png_base64(qr),
    }
    inline, _ = embedded(styled, fields=CERTIFICATE_FIELDS)
    return generate_image_bytes(
        template_path="events/certificate.html",
        context={"email_payload": payload, "style": inline, "qr_code_url": qr_data_url(qr)},
        width=image_width(styled, default=1400),
    ).getvalue()


def _read_meta(key: str) -> Optional[dict]:
    raw = objects.fetch(key, quiet_if_missing=True)
    if not raw:
        return None
    try:
        meta = json.loads(raw)
    except ValueError:
        return None
    return meta if isinstance(meta, dict) and meta.get("made_at") else None


def _keep(png_key: str, meta_key: str, png: bytes, meta: dict) -> None:
    # The picture first: a meta file means its picture is there.
    objects.put_bytes(png_key, png, "image/png")
    objects.put_bytes(meta_key, json.dumps(meta).encode(), "application/json")


async def sample_preview(session, event: Events) -> dict:
    """{image_url, made_at, design_version, serial, sample_name, guests,
    guests_basis, estimate: {minutes, per_minute, text}, cached}."""
    from app.api.events.tickets import design_version_of

    from sqlalchemy.orm import joinedload, selectinload

    # Its club and co-hosts loaded: the designs print "hosted by" (app/api/cohosts).
    event = await session.scalar(
        select(Events).options(joinedload(Events.club), selectinload(Events.cohost_clubs))
        .where(Events.id == event.id).execution_options(populate_existing=True)
    )
    style = await get_template_for_event(session, event.id)
    guests, basis = await _guests(session, event)
    club = getattr(event, "club", None)
    serial = serial_for(club.name if club else "")
    version = design_version_of(style)
    start = event.event_datetime
    print_ = doc_cache.fingerprint(
        "certificate-sample", style, SAMPLE_NAME, serial, event.name, start.isoformat() if start else None,
        event.location_name, club.name if club else None, getattr(event, "duration", None),
    )
    png_key, meta_key = _keys(event.id, version, print_)
    await session.commit()  # no connection is held while it is drawn

    meta = await asyncio.to_thread(_read_meta, meta_key)
    cached = meta is not None
    if meta is None:
        from app.api.doc_presets import engine as preset_engine
        from app.core.layout import pool

        began = time.monotonic()
        try:
            png = await _draw(event, style, serial)
        except preset_engine.Unavailable as exc:
            preset_engine.unavailable("certificate", exc)
            raise CustomHTTPException(503, message=preset_engine.PREVIEW_UNAVAILABLE, error_code="RENDER_UNAVAILABLE")
        except pool.RenderBusy:
            raise CustomHTTPException(503, message="The preview is taking too long. Try again in a moment.", error_code="RENDER_BUSY")
        except ValueError as exc:
            raise CustomHTTPException(422, message=f"This design cannot be drawn for the sample guest: {exc}", error_code="DESIGN_INCOMPLETE")
        meta = {"made_at": datetime.now(timezone.utc).isoformat(), "render_seconds": round(time.monotonic() - began, 3)}
        try:
            await asyncio.to_thread(_keep, png_key, meta_key, png, meta)
        except Exception:  # noqa: BLE001 - without a kept picture there is no link to give
            logger.exception("certificate sample for event %s could not be kept", event.id)
            raise CustomHTTPException(503, message="The preview could not be saved. Try again in a moment.", error_code="STORAGE_UNAVAILABLE")
    return {
        "image_url": objects.presigned_url(png_key, expires=URL_SECONDS),
        "made_at": meta["made_at"],
        "design_version": version,
        "serial": serial,
        "sample_name": SAMPLE_NAME,
        "guests": guests,
        "guests_basis": basis,
        "estimate": estimate(guests, float(meta.get("render_seconds") or 0)),
        "cached": cached,
    }
