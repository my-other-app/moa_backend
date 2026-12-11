"""Referral routes (batch 24, docs/scale/BATCH24_REFERRALS.md).

- Guest: GET /referrals/tickets/{ticket_id} (the W12.4 page; the ticket's
  holder, signed in or with the poster link's `s`), GET /me/wallet.
- Club (under /events/{event_id}, so the co-host gate and the team roles
  apply): settings, the list, the review queue, freeze, winners, collected.
  The credit is money: only the host's owner/admins set it.
- Admin: GET /admin/referrals (totals), POST /admin/referrals/{id}/void (audited).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.event_designs import router as event_designs
from app.api.referrals import service, wallet
from app.core.auth.dependencies import ClubAuth, GuestAuth, OptionalAuth
from app.core.auth.permissions import ModerateAuth
from app.core.auth.dependencies import AdminAuth
from app.core.rate_limit import limiter
from app.db.core import SessionDep
from app.response import CustomHTTPException

router = APIRouter(tags=["referrals"])

PER_TICKET = "120/minute"


def _ticket_key(request: Request) -> str:
    return "referrals:" + str((request.path_params or {}).get("ticket_id") or "")[:60]


# ─── Guest ───────────────────────────────────────────────────────────────


@router.get("/referrals/tickets/{ticket_id}", summary="The guest's referral page (W12.4): link, counts, leaders")
@limiter.limit(PER_TICKET, key_func=_ticket_key)
async def guest_page(request: Request, session: SessionDep, ticket_id: str, user: OptionalAuth = None,
                     s: Optional[str] = Query(None, max_length=64),
                     device_id: Optional[str] = Query(None, max_length=128, description="The site's device_id cookie (kept hashed)")) -> dict:
    from app.api.guest_posters import service as posters

    registration = await posters.holder(session, ticket_id, user, s)
    if registration.is_deleted:
        raise CustomHTTPException(409, message="This ticket was given back.", error_code="TICKET_CANCELLED")
    return await service.guest_page(session, registration, device_id=device_id)


@router.get("/me/wallet", summary="The signed-in person's referral credit, by club, and its history")
async def my_wallet(session: SessionDep, user: GuestAuth, before: Optional[str] = Query(None, max_length=40),
                    limit: int = Query(30, ge=1, le=100)) -> dict:
    return await wallet.page(session, user.id, before=before, limit=limit)


# ─── Club ────────────────────────────────────────────────────────────────


class SettingsBody(BaseModel):
    enabled: Optional[bool] = None
    reward_text: Optional[str] = Field(None, max_length=120)
    top_n: Optional[int] = Field(None, ge=1, le=50)
    merch_item_id: Optional[str] = Field(None, max_length=40)
    credit_paise: Optional[int] = Field(None, ge=0, le=1_000_000)
    credit_cap_paise: Optional[int] = Field(None, ge=0, le=10_000_000)
    ends_at: Optional[datetime] = None


def _money_ok(request: Request, event, user) -> bool:
    """The credit is money: the host's owner and admins (and platform admins)."""
    from app.api.club_access import policy
    from app.api.club_access import service as club_access
    from app.api.cohosts import access as cohosts
    from app.api.events.access import is_admin_user

    if is_admin_user(user):
        return True
    if cohosts.granted(event.id, user.id):
        return False
    return policy.allows_event_money(club_access.role_of(request))


@router.get("/events/{event_id}/referrals/settings", summary="The event's referral programme")
async def get_settings(session: SessionDep, user: ClubAuth, event_id: int) -> dict:
    await event_designs._event_for_editing(session, user, event_id)
    return service.settings_out(await service.settings_of(session, event_id), event_id)


@router.put("/events/{event_id}/referrals/settings", summary="Turn referrals on or off; the prize, top N, the optional credit")
async def put_settings(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: SettingsBody) -> dict:
    event = await event_designs._event_for_editing(session, user, event_id)
    sent = {k: getattr(body, k) for k in body.model_fields_set}
    if any(k in sent for k in ("credit_paise", "credit_cap_paise")) and not _money_ok(request, event, user):
        current = await service.settings_of(session, event_id)
        same = all(int(sent.get(k) or 0) == int(getattr(current, k, 0) or 0) for k in ("credit_paise", "credit_cap_paise") if k in sent)
        if not same:
            raise CustomHTTPException(403, message="Only the host's owner or admins can set the referral credit.",
                                      error_code="REFERRAL_CREDIT_FORBIDDEN")
    for key in ("enabled", "top_n", "credit_paise", "credit_cap_paise"):
        if key in sent and sent[key] is None:
            sent.pop(key)
    if "merch_item_id" in sent and not sent["merch_item_id"]:
        sent["merch_item_id"] = None
    if "reward_text" in sent:
        sent["reward_text"] = (" ".join((sent["reward_text"] or "").split()) or None)
    return await service.put_settings(session, event, sent, user)


@router.get("/events/{event_id}/referrals", summary="Every referrer, by rank, and the totals")
async def club_list(session: SessionDep, user: ClubAuth, event_id: int, cursor: Optional[str] = Query(None, max_length=12),
                    limit: int = Query(service.PAGE, ge=1, le=200)) -> dict:
    event = await event_designs._event_for_editing(session, user, event_id)
    return await service.club_list(session, event, cursor=cursor, limit=limit)


@router.get("/events/{event_id}/referrals/review", summary="Referrals held for the club to confirm or reject")
async def review_queue(session: SessionDep, user: ClubAuth, event_id: int) -> dict:
    event = await event_designs._event_for_editing(session, user, event_id)
    return await service.review_queue(session, event)


@router.post("/events/{event_id}/referrals/{referral_id}/confirm", summary="Count a referral held for review")
async def confirm(session: SessionDep, user: ClubAuth, event_id: int, referral_id: str) -> dict:
    event = await event_designs._event_for_editing(session, user, event_id)
    return await service.review(session, event, referral_id, confirm=True, user=user)


@router.post("/events/{event_id}/referrals/{referral_id}/reject", summary="Don't count a referral held for review")
async def reject(session: SessionDep, user: ClubAuth, event_id: int, referral_id: str) -> dict:
    event = await event_designs._event_for_editing(session, user, event_id)
    return await service.review(session, event, referral_id, confirm=False, user=user)


@router.post("/events/{event_id}/referrals/winners/freeze", summary="Freeze the board now: the top N win")
async def freeze(session: SessionDep, user: ClubAuth, event_id: int) -> dict:
    event = await event_designs._event_for_editing(session, user, event_id)
    return await service.freeze(session, event)


@router.get("/events/{event_id}/referrals/winners", summary="The winners and whether they collected the prize")
async def winners(session: SessionDep, user: ClubAuth, event_id: int) -> list[dict]:
    event = await event_designs._event_for_editing(session, user, event_id)
    return await service.winners(session, event)


@router.post("/events/{event_id}/referrals/winners/{registration_id}/collected", summary="The swag desk's tick: the prize was handed out")
async def collected(session: SessionDep, user: ClubAuth, event_id: int, registration_id: str,
                    undo: bool = Query(False, description="Take the tick back")) -> dict:
    event = await event_designs._event_for_editing(session, user, event_id)
    return await service.collected(session, event, registration_id, user, undo=undo)


# ─── Admin ───────────────────────────────────────────────────────────────


class VoidBody(BaseModel):
    reason: str = Field(..., min_length=3, max_length=300)


@router.get("/admin/referrals", summary="Referral totals: everywhere, a club's or an event's")
async def admin_totals(session: SessionDep, user: AdminAuth, club_id: Optional[int] = Query(None),
                       event_id: Optional[int] = Query(None)) -> dict:
    out = await service.totals(session, [event_id] if event_id is not None else None, club_id=club_id)
    from app.api.referrals.models import ReferralSettings

    on = select(ReferralSettings.event_id).where(ReferralSettings.enabled == True)  # noqa: E712
    if event_id is not None:
        on = on.where(ReferralSettings.event_id == event_id)
    if club_id is not None:
        from app.api.events.models import Events

        on = on.where(ReferralSettings.event_id.in_(select(Events.id).where(Events.club_id == club_id)))
    from sqlalchemy import func

    out["events_on"] = int(await session.scalar(select(func.count()).select_from(on.subquery())) or 0)
    return out


@router.post("/admin/referrals/{referral_id}/void", summary="Void a referral (its credit taken back); audited")
async def admin_void(request: Request, session: SessionDep, admin: ModerateAuth, referral_id: str, body: VoidBody) -> dict:
    return await service.void(session, referral_id, reason=body.reason.strip(), admin=admin, request=request)
