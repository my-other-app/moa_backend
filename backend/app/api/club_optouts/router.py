"""The unsubscribe link of a club's marketing-style emails (batch 18).

- GET  /unsubscribe/club?c&h[&e][&m]&t: a page with a button; it changes
  nothing (a link scanner opens links).
- POST the same: unsubscribes. The mail app's one-click button (RFC 8058)
  POSTs here too, with the body "List-Unsubscribe=One-Click".
- POST /unsubscribe/club/undo?…: the page's Undo, with the same signature.

Batch 19, the follower digest's one-click link (List-Unsubscribe), which
covers every club the digest listed:
- GET  /unsubscribe/digest?d&h&t: the page; changes nothing.
- POST the same: unsubscribes from each of those clubs.
- POST /unsubscribe/digest/undo?…: subscribes again to each.

A bad or altered link gets a page saying so, never an error.
"""
import html
from typing import Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from app.api.club_optouts import service
# Imported here so its jobs are registered wherever the app is (the API and the worker).
from app.api.follower_digest import service as digest
from app.api.clubs.models import Clubs
from app.api.events.models import Events
from app.core.rate_limit import limiter
from app.db.core import SessionDep

router = APIRouter(prefix="/unsubscribe", tags=["email"])

BAD = ("This link doesn't work", "It may have been copied only in part. Use the link at the foot of the club's latest email.")


def _page(title: str, body: str, form: Optional[str] = None, button: str = "", note: str = "") -> HTMLResponse:
    esc = html.escape
    action = (f'<form method="post" action="{esc(form, quote=True)}"><button type="submit" style="padding:10px 18px;border-radius:6px;'
              f'border:0;background:#2C333D;color:#fff;font-weight:600">{esc(button)}</button></form>') if form else ""
    extra = f'<p style="color:#6B7280;font-size:13px;margin-top:24px">{esc(note)}</p>' if note else ""
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta name="robots" content="noindex"><title>{esc(title)}</title></head>'
        '<body style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#2C333D;max-width:480px;margin:40px auto;padding:0 16px">'
        f"<h1 style=\"font-size:20px\">{esc(title)}</h1><p>{esc(body)}</p>{action}{extra}</body></html>",
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


async def _club_name(session, club_id: int) -> Optional[str]:
    return await session.scalar(select(Clubs.name).where(Clubs.id == club_id).execution_options(include_deleted=True))


def _query(request: Request) -> str:
    return request.url.query


@router.get("/club", summary="A club email's unsubscribe page", response_class=HTMLResponse, include_in_schema=False)
@limiter.limit("60/minute")
async def unsubscribe_page(
    request: Request, session: SessionDep,
    c: int = Query(...), h: str = Query(..., max_length=64), t: str = Query(..., max_length=64),
    e: Optional[int] = Query(None), m: Optional[str] = Query(None, max_length=40),
) -> HTMLResponse:
    name = await _club_name(session, c) if service.token_ok(c, h, e, m, t) else None
    if name is None:
        return _page(*BAD)
    return _page(
        f"Stop emails from {name}?",
        f"You won't get {name}'s announcements and updates by email any more. Your tickets, reminders and receipts still come.",
        form=f"{request.url.path}?{_query(request)}", button="Unsubscribe",
    )


@router.post("/club", summary="Unsubscribe from a club's updates (the email's link, one-click too)", response_class=HTMLResponse, include_in_schema=False)
@limiter.limit("60/minute")
async def unsubscribe(
    request: Request, session: SessionDep,
    c: int = Query(...), h: str = Query(..., max_length=64), t: str = Query(..., max_length=64),
    e: Optional[int] = Query(None), m: Optional[str] = Query(None, max_length=40),
) -> HTMLResponse:
    name = await _club_name(session, c) if service.token_ok(c, h, e, m, t) else None
    if name is None:
        return _page(*BAD)
    one_click = "List-Unsubscribe=One-Click" in (await request.body()).decode("utf-8", "replace")
    event_id = await session.scalar(select(Events.id).where(Events.id == e).execution_options(include_deleted=True)) if e else None
    await service.unsubscribe(session, c, h, event_id=event_id, message_id=m, source="one_click" if one_click else "link")
    return _page(
        "You're unsubscribed",
        f"{name} won't send you announcements and updates by email any more. Your tickets, reminders and receipts still come.",
        form=f"{request.url.path}/undo?{_query(request)}", button="Undo", note="Unsubscribed by mistake? Undo it here.",
    )


@router.post("/club/undo", summary="Undo an unsubscribe from a club's updates", response_class=HTMLResponse, include_in_schema=False)
@limiter.limit("30/minute")
async def undo(
    request: Request, session: SessionDep,
    c: int = Query(...), h: str = Query(..., max_length=64), t: str = Query(..., max_length=64),
    e: Optional[int] = Query(None), m: Optional[str] = Query(None, max_length=40),
) -> HTMLResponse:
    name = await _club_name(session, c) if service.token_ok(c, h, e, m, t) else None
    if name is None:
        return _page(*BAD)
    await service.resubscribe(session, c, h)
    return _page("You're subscribed again", f"You'll get {name}'s announcements and updates by email again.")


# ─── The follower digest's link (batch 19) ──────────────────────────────


def _names(clubs: list[dict]) -> str:
    names = [c.get("name") or "a club" for c in clubs]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


async def _digest_clubs(session, d: int, h: str, t: str) -> list[dict]:
    if not digest.digest_token_ok(d, h, t):
        return []
    return await digest.clubs_of(session, d)


@router.get("/digest", summary="The follower digest's unsubscribe page", response_class=HTMLResponse, include_in_schema=False)
@limiter.limit("60/minute")
async def digest_page(request: Request, session: SessionDep, d: int = Query(...), h: str = Query(..., max_length=64),
                      t: str = Query(..., max_length=64)) -> HTMLResponse:
    clubs = await _digest_clubs(session, d, h, t)
    if not clubs:
        return _page(*BAD)
    names = _names(clubs)
    return _page(
        f"Stop emails from {names}?",
        f"You won't get updates from {names} by email any more. Your tickets, reminders and receipts still come.",
        form=f"{request.url.path}?{_query(request)}", button="Unsubscribe",
    )


@router.post("/digest", summary="Unsubscribe from every club in a follower digest (one-click too)", response_class=HTMLResponse, include_in_schema=False)
@limiter.limit("60/minute")
async def digest_unsubscribe(request: Request, session: SessionDep, d: int = Query(...), h: str = Query(..., max_length=64),
                             t: str = Query(..., max_length=64)) -> HTMLResponse:
    clubs = await _digest_clubs(session, d, h, t)
    if not clubs:
        return _page(*BAD)
    one_click = "List-Unsubscribe=One-Click" in (await request.body()).decode("utf-8", "replace")
    for c in clubs:
        await service.unsubscribe(session, int(c["club_id"]), h, source="one_click" if one_click else "link")
    names = _names(clubs)
    return _page(
        "You're unsubscribed",
        f"{names} won't send you updates by email any more. Your tickets, reminders and receipts still come.",
        form=f"{request.url.path}/undo?{_query(request)}", button="Undo", note="Unsubscribed by mistake? Undo it here.",
    )


@router.post("/digest/undo", summary="Undo a follower digest unsubscribe", response_class=HTMLResponse, include_in_schema=False)
@limiter.limit("30/minute")
async def digest_undo(request: Request, session: SessionDep, d: int = Query(...), h: str = Query(..., max_length=64),
                      t: str = Query(..., max_length=64)) -> HTMLResponse:
    clubs = await _digest_clubs(session, d, h, t)
    if not clubs:
        return _page(*BAD)
    for c in clubs:
        await service.resubscribe(session, int(c["club_id"]), h)
    return _page("You're subscribed again", f"You'll get updates from {_names(clubs)} by email again.")
