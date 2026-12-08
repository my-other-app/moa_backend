"""Event alerts (batch 5, items 8 and 10).

- POST /event-alerts: "email me new events like this" (kind=search, the
  events list's filters) or "tell me about the next one" / "tell me the new
  date" (kind=club_next, an event's id: its club's next event).
- GET/POST /event-alerts/confirm?a&t, GET/POST /event-alerts/unsubscribe?a&t:
  the mails' signed links (a page with a button; POST does it, one-click too).
- GET /user/event-alerts (keyset), DELETE /user/event-alerts/{id}: my alerts.
"""
import html
from typing import Literal, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.api.event_alerts import service
from app.core.auth.dependencies import OptionalAuth, UserAuth
from app.core.rate_limit import limiter
from app.db.core import SessionDep

router = APIRouter(prefix="/event-alerts", tags=["event alerts"])
user_router = APIRouter(prefix="/user/event-alerts", tags=["user"])


class AlertIn(BaseModel):
    kind: Literal["search", "club_next"] = "search"
    #: Left out when signed in: the account's address.
    email: Optional[str] = Field(None, max_length=254)
    #: kind=search: the events list's filters (q, category, topic, interest, type, price, lat, lng, radius_km).
    filters: dict = Field(default_factory=dict)
    #: What the mails call it ("Tech events near Kochi"); ≤120.
    label: Optional[str] = Field(None, max_length=120)
    #: kind=club_next: the event whose club's next event to tell about.
    event_id: Optional[int] = None


class AlertOut(BaseModel):
    status: Literal["active", "confirm_sent"]
    kind: str
    id: Optional[str] = None
    label: Optional[str] = None
    filters: Optional[dict] = None
    club_id: Optional[int] = None
    source_event_id: Optional[int] = None
    created_at: Optional[str] = None
    last_sent_at: Optional[str] = None


class AlertPage(BaseModel):
    items: list[AlertOut]
    next: Optional[str] = None


@router.post("", summary="Email me new events like this, or about the club's next event (double opt-in)")
@limiter.limit("10/hour")
async def subscribe(request: Request, session: SessionDep, user: OptionalAuth, body: AlertIn) -> AlertOut:
    """Signed in with a verified address (and no other address given): on at
    once. Otherwise a confirmation mail goes and `status` is confirm_sent; a
    stranger is told only that. 422 TOO_MANY_ALERTS past 20 live alerts per
    address; 404 for a club_next event the public cannot open."""
    return AlertOut(**await service.subscribe(
        session, kind=body.kind, email=body.email, user=user, filters=body.filters, label=body.label, event_id=body.event_id,
    ))


def _page(title: str, body: str, form: Optional[str] = None, button: str = "") -> HTMLResponse:
    esc = html.escape
    action = (f'<form method="post" action="{esc(form, quote=True)}"><button type="submit" style="padding:10px 18px;border-radius:6px;'
              f'border:0;background:#2C333D;color:#fff;font-weight:600">{esc(button)}</button></form>') if form else ""
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta name="robots" content="noindex"><title>{esc(title)}</title></head>'
        '<body style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#2C333D;max-width:480px;margin:40px auto;padding:0 16px">'
        f"<h1 style=\"font-size:20px\">{esc(title)}</h1><p>{esc(body)}</p>{action}</body></html>",
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


BAD = ("This link doesn't work", "It may be old, or the alert has ended. You can set a new one from the events list.")


@router.get("/confirm", summary="The confirmation mail's page", response_class=HTMLResponse, include_in_schema=False)
async def confirm_page(request: Request, a: str = Query(..., max_length=64), t: str = Query(..., max_length=64)) -> HTMLResponse:
    if not service.token_ok(a, "confirm", t):
        return _page(*BAD)
    return _page("Turn this alert on?", "We'll email you when new events match. Every mail has a link to stop them.",
                 form=f"{request.url.path}?{request.url.query}", button="Turn it on")


@router.post("/confirm", summary="Confirm an alert (the mail's link)", response_class=HTMLResponse, include_in_schema=False)
async def confirm(session: SessionDep, a: str = Query(..., max_length=64), t: str = Query(..., max_length=64)) -> HTMLResponse:
    if await service.confirm(session, a, t) is None:
        return _page(*BAD)
    return _page("Your alert is on", "We'll email you when new events match.")


@router.get("/unsubscribe", summary="The alert mail's unsubscribe page", response_class=HTMLResponse, include_in_schema=False)
async def unsubscribe_page(request: Request, a: str = Query(..., max_length=64), t: str = Query(..., max_length=64)) -> HTMLResponse:
    if not service.token_ok(a, "unsubscribe", t):
        return _page(*BAD)
    return _page("Stop this alert?", "You won't get these emails any more.", form=f"{request.url.path}?{request.url.query}", button="Stop the emails")


@router.post("/unsubscribe", summary="Stop an alert (the mail's link, one-click too)", response_class=HTMLResponse, include_in_schema=False)
async def unsubscribe(session: SessionDep, a: str = Query(..., max_length=64), t: str = Query(..., max_length=64)) -> HTMLResponse:
    if not await service.unsubscribe(session, a, t):
        return _page(*BAD)
    return _page("Alert stopped", "You won't get these emails any more.")


@user_router.get("", summary="My event alerts, newest first")
async def my_alerts(session: SessionDep, user: UserAuth, after: Optional[str] = Query(None, max_length=200), limit: int = Query(20, ge=1, le=50)) -> AlertPage:
    return AlertPage(**await service.mine(session, user, after=after, limit=limit))


@user_router.delete("/{alert_id}", summary="Stop one of my event alerts")
async def remove_alert(session: SessionDep, user: UserAuth, alert_id: str) -> dict:
    await service.remove(session, user, alert_id)
    return {"ok": True}
