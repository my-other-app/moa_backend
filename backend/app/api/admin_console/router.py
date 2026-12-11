"""Routes of the admin redesign's batch 3 (docs/scale/BATCH3.md)."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from app.api.admin_console import needs_you as needs_you_mod
from app.api.admin_console import owner_mail  # noqa: F401 - registers its mail job at start
from app.core.auth.dependencies import AdminAuth, ClubAuth
from app.api.admin_console.push import PUSH_RATE
from app.core.auth.permissions import BroadcastAuth, ContentAuth, DestroyAuth, ExportDataAuth, ModerateAuth
from app.core.rate_limit import account_or_address, limiter
from app.db.core import SessionDep

router = APIRouter(prefix="/admin", tags=["admin-console"])


@router.get("/needs-you", summary="Every queue waiting on the team, with its oldest (cached 30 s)")
async def needs_you(session: SessionDep, user: AdminAuth) -> dict:
    return await needs_you_mod.needs_you(session)


@router.get("/health", summary="Platform health: API, database, queue, mail, WhatsApp, push, payments, webhooks (cached 15 s)")
async def platform_health(session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import health

    return await health.health(session)


@router.get("/jobs-summary", summary="Jobs page figures: waiting (oldest), running, stuck, failed today, per queue")
async def jobs_summary(session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import health
    from app.core.auth.permissions import SEE_INTERNAL, ensure_can

    ensure_can(user, SEE_INTERNAL)
    return await health.job_figures(session)


@router.get("/search", summary="One search across people, clubs, events, organisations and payments (capped per group)")
async def admin_search(
    session: SessionDep,
    user: AdminAuth,
    q: str = Query(..., min_length=1, max_length=100),
    per_group: int = Query(5, ge=1, le=20),
    groups: Optional[str] = Query(None, description="Comma list of people, clubs, events, orgs, payments; default all"),
) -> dict:
    from app.api.admin_console import search as search_mod

    wanted = {g.strip() for g in groups.split(",")} if groups else None
    return await search_mod.search(session, q, per_group=per_group, groups=wanted)


# ─── My alerts: each admin's own bell (G4) ──────────────────────────────────


class MutedKindsIn(BaseModel):
    muted_kinds: list[str] = Field(default_factory=list, max_length=100)


@router.get("/my-alerts", summary="My bell: alerts with my own read state, newest first (keyset)")
async def my_alerts(
    session: SessionDep, user: AdminAuth,
    unread: bool = Query(False), kind: Optional[str] = Query(None, max_length=40),
    before: Optional[int] = Query(None, ge=1, description="next_before of the previous page"),
    limit: int = Query(30, ge=1, le=100), include_muted: bool = Query(False),
) -> dict:
    from app.api.admin_console import my_alerts as mine

    return await mine.list_mine(session, user.id, unread=unread, kind=kind, before=before, limit=limit, include_muted=include_muted)


@router.get("/my-alerts/unread-count", summary="How many alerts are unread for me")
async def my_alerts_unread(session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import my_alerts as mine

    return {"unread": await mine.unread_count(session, user.id)}


@router.post("/my-alerts/read-all", summary="Mark every alert (or one kind) read for me")
async def my_alerts_read_all(session: SessionDep, user: AdminAuth, kind: Optional[str] = Query(None, max_length=40)) -> dict:
    from app.api.admin_console import my_alerts as mine

    updated = await mine.mark_all_read(session, user.id, kind=kind)
    await session.commit()
    return {"updated": updated, "unread": await mine.unread_count(session, user.id)}


@router.post("/my-alerts/{alert_id}/read", summary="Mark one alert read for me")
async def my_alerts_read_one(alert_id: int, session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import my_alerts as mine

    await mine.mark_read(session, user.id, alert_id)
    await session.commit()
    return {"id": alert_id, "read": True, "unread": await mine.unread_count(session, user.id)}


@router.get("/my-alerts/prefs", summary="Choose what I get: every kind, and which I muted")
async def my_alerts_prefs(session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import my_alerts as mine

    return await mine.prefs(session, user.id)


@router.put("/my-alerts/prefs", summary="Mute kinds in my own bell (changes nobody else's)")
async def my_alerts_set_prefs(body: MutedKindsIn, session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import my_alerts as mine

    await mine.set_muted(session, user.id, body.muted_kinds)
    await session.commit()
    return await mine.prefs(session, user.id)


@router.get("/my-week", summary="My day's This week: cases solved, first reply median, follow-ups done, leads moved")
async def my_week(session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import my_week as week

    return await week.my_week(session, user.id)


# ─── Mail / WhatsApp into a support case (G6) ────────────────────────────────


from app.api.support.schemas import ToLeadIn  # noqa: E402


class ToCaseIn(BaseModel):
    topic: Optional[str] = Field(None, max_length=30)
    priority: Optional[str] = Field(None, pattern="^(low|normal|high|urgent)$")


async def _case_answer(session, case, created: bool) -> dict:
    return {"created": created, "case": {"id": case.id, "number": case.number, "subject": case.subject, "status": case.status,
                                         "assignee_id": case.assignee_id}}


@router.post("/mail/threads/{thread_id}/to-case", summary="Turn a shared-inbox thread into a support case (once)")
async def mail_to_case(thread_id: int, request: Request, session: SessionDep, user: AdminAuth, body: Optional[ToCaseIn] = None) -> dict:
    from app.api.admin_console import to_case

    body = body or ToCaseIn()
    case, created = await to_case.from_mail(session, user, thread_id, topic=body.topic, priority=body.priority, request=request)
    await session.commit()
    return await _case_answer(session, case, created)


@router.post("/whatsapp/inbox/{conversation_id}/to-case", summary="Turn a WhatsApp chat into a support case (once)")
async def whatsapp_to_case(conversation_id: int, request: Request, session: SessionDep, user: AdminAuth,
                           body: Optional[ToCaseIn] = None) -> dict:
    from app.api.admin_console import to_case

    body = body or ToCaseIn()
    case, created = await to_case.from_whatsapp(session, user, conversation_id, topic=body.topic, priority=body.priority, request=request)
    await session.commit()
    return await _case_answer(session, case, created)


@router.post("/mail/threads/{thread_id}/to-lead", summary="Turn a shared-inbox thread into a sales lead (through its case)", status_code=201)
async def mail_to_lead(thread_id: int, body: ToLeadIn, request: Request, session: SessionDep, user: AdminAuth) -> dict:
    """N3 "Turn into a lead" (batch 6): the thread's case (made once, as
    to-case does), then that case's lead, as `POST /support/cases/{id}/to-lead`.
    Support-desk rights (a case is made); the lead's own checks as there."""
    from app.api.admin_console import to_case
    from app.api.leads import service as leads
    from app.api.support import cases, teams
    rights = await teams.rights_of(session, user)
    rights.require("turn a mail into a lead", support=True)
    case, _ = await to_case.from_mail(session, user, thread_id, topic=None, priority=None, request=request)
    case = await cases.get_case(session, case.id, lock=True)
    lead = await leads.from_case(session, case, body.type, user, rights, name=body.name, force=body.force)
    await cases.audit(session, user, "case.to_lead", case, f"Case #{case.number} became lead {lead.name}", {"lead_id": lead.id, "thread_id": thread_id},
                      request=request)
    await session.commit()
    return await leads.detail(session, lead, rights)


@router.get("/mail/threads/{thread_id}/lead-match", summary="'Already a lead': leads whose contact is the sender, or whose domain is the sender's (D9)")
async def mail_lead_match(thread_id: int, session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import lead_match
    from app.api.support import teams

    rights = await teams.rights_of(session, user)
    rights.require("see the leads", support=True, sales=True)
    return await lead_match.for_thread(session, thread_id)


# ─── Club application checks (G8) ───────────────────────────────────────────


@router.get("/clubs/checks", summary="Application checks for up to 50 clubs (the Applications list's Checks column)")
async def clubs_checks(session: SessionDep, user: AdminAuth, ids: str = Query(..., max_length=600, description="Comma list of club ids")) -> dict:
    from app.api.admin_console import club_checks

    try:
        wanted = [int(x) for x in ids.split(",") if x.strip()]
    except ValueError:
        from app.response import CustomHTTPException

        raise CustomHTTPException(422, message="ids is a comma list of numbers.", error_code="INVALID_IDS")
    return {"items": await club_checks.checks(session, wanted), "max_ids": club_checks.MAX_IDS}


@router.get("/clubs/{club_id}/checks", summary="One club's application checks and similar clubs (C1)")
async def club_checks_one(club_id: int, session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import club_checks
    from app.response import CustomHTTPException

    found = await club_checks.checks(session, [club_id])
    if not found:
        raise CustomHTTPException(404, message="There's no such club.", error_code="CLUB_NOT_FOUND")
    return found[0]


# ─── Avatars: hide, order, usage (G16) ─────────────────────────────────────


class AvatarOrderIn(BaseModel):
    ids: list[int] = Field(..., max_length=500)


@router.get("/avatars", summary="Every avatar with people using it, hidden or shown, in the order offered")
async def avatars_list(session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import avatars

    return await avatars.listing(session)


async def _avatar_hidden(session, user, request, avatar_id: int, hidden: bool) -> dict:
    from app.api.admin_console import avatars
    from app.api.audit import service as audit

    row = await avatars.set_hidden(session, avatar_id, hidden)
    await audit.record(session, actor=user, action="avatar.hide" if hidden else "avatar.show", entity_type="avatar",
                       entity_id=avatar_id, summary=f"{'Hid' if hidden else 'Showed'} avatar “{row.name}”", request=request)
    await session.commit()
    return {"id": row.id, "is_hidden": bool(row.is_hidden)}


@router.post("/avatars/{avatar_id}/hide", summary="Hide an avatar: no longer offered (people who have it keep it)")
async def avatar_hide(avatar_id: int, request: Request, session: SessionDep, user: ContentAuth) -> dict:
    return await _avatar_hidden(session, user, request, avatar_id, True)


@router.post("/avatars/{avatar_id}/show", summary="Offer a hidden avatar again")
async def avatar_show(avatar_id: int, request: Request, session: SessionDep, user: ContentAuth) -> dict:
    return await _avatar_hidden(session, user, request, avatar_id, False)


@router.put("/avatars/order", summary="The order avatars are offered in (the first 12 at sign-up)")
async def avatars_order(body: AvatarOrderIn, request: Request, session: SessionDep, user: ContentAuth) -> dict:
    from app.api.admin_console import avatars
    from app.api.audit import service as audit

    n = await avatars.reorder(session, body.ids)
    await audit.record(session, actor=user, action="avatar.reorder", entity_type="avatar", summary=f"Reordered {n} avatars",
                       details={"ids": body.ids[:50]}, request=request)
    await session.commit()
    return {"ordered": n}


# ─── Push to everyone (G17) ─────────────────────────────────────────────────


class PushIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=50)
    body: str = Field(..., min_length=1, max_length=150)
    #: Where a tap opens: an app path ("/events/abc") or an https address.
    link: Optional[str] = Field(None, max_length=500, pattern=r"^(/[^\s]*|https://[^\s]+)$")
    #: Empty: everyone. Otherwise up to 4 topic ids.
    topic_ids: list[int] = Field(default_factory=list, max_length=4)
    image_url: Optional[str] = Field(None, max_length=1000, pattern=r"^https://[^\s]+$")
    dry_run: bool = False
    #: Only to my own devices; not counted against the day.
    test: bool = False
    #: A real send: the admin types "SEND" (batch 4 B). Not needed for dry_run or test.
    confirm: Optional[str] = Field(None, max_length=10)


@router.get("/push", summary="Push composer: today's limit, what is left, reach of everyone, recent pushes")
async def push_summary(session: SessionDep, user: BroadcastAuth) -> dict:
    from app.api.admin_console import push

    return await push.summary(session)


@router.post("/push/broadcast", summary="Push to everyone or to topics (Content, Owner; daily cap; logged)")
@limiter.limit(PUSH_RATE, key_func=account_or_address)
async def push_broadcast(request: Request, body: PushIn, session: SessionDep, user: BroadcastAuth) -> dict:
    from app.api.admin_console import push

    return await push.send(session, user, title=body.title.strip(), body=body.body.strip(), link=body.link,
                           topic_ids=body.topic_ids, dry_run=body.dry_run, test=body.test, image_url=body.image_url, request=request,
                           confirm=body.confirm)


@router.get("/delivery-health", summary="Delivery health: email delivered % (7 days), blocked addresses, WhatsApp templates, failing club webhooks")
async def delivery_health(session: SessionDep, user: AdminAuth) -> dict:
    from app.api.admin_console import delivery_health as dh

    return await dh.delivery_health(session)


@router.post("/delivery-health/webhooks/{endpoint_id}/tell-club", summary="Tell a club its webhook endpoint keeps failing (bell + mail; once a day)")
async def delivery_health_tell_club(endpoint_id: str, request: Request, session: SessionDep, user: ModerateAuth) -> dict:
    from app.api.admin_console import delivery_health as dh

    out = await dh.tell_club(session, user, endpoint_id, request=request)
    await session.commit()
    return out


class OwnerMailIn(BaseModel):
    subject: str = Field(..., min_length=1, max_length=150)
    message: str = Field(..., min_length=1, max_length=5000)


@router.post("/clubs/{club_id}/email-owner", summary="Email a club's owner from the plans page (Support or Finance; logged)")
@limiter.limit("20/hour", key_func=account_or_address)
async def club_email_owner(request: Request, club_id: int, body: OwnerMailIn, session: SessionDep, user: AdminAuth) -> dict:
    out = await owner_mail.email_owner(session, user, club_id, subject=body.subject, message=body.message, request=request)
    await session.commit()
    return out


# ─── Trash: badges and speakers (G28) ───────────────────────────────────────


@router.get("/trash/deleted-by", summary="Who put these clubs, events or organisations in the Trash, and when (D23)")
async def trash_deleted_by(session: SessionDep, user: AdminAuth,
                           kind: str = Query(..., pattern="^(club|event|org)$"),
                           ids: str = Query(..., max_length=600, description="Comma list of ids (≤50), the Trash page's rows")) -> dict:
    """S5's "deleted by" for the three older Trash lists (batch 6, D23): the
    newest delete in the activity log for each id (ix_audit_entity), one
    query for the page. `removed_for_good_at` is null for every row: the
    Trash keeps things until an admin deletes them for good (no timed purge
    exists; one would need the owner's word)."""
    import sqlalchemy as sa

    from app.api.audit.models import AdminAuditLogs as A

    try:
        wanted = sorted({int(x) for x in ids.split(",") if x.strip()})[:50]
    except ValueError:
        from app.response import CustomHTTPException

        raise CustomHTTPException(422, message="ids is a comma list of numbers", error_code="BAD_IDS")
    # Batch 22: a club turned down (club.reject) is in the Trash too: `how`
    # says which, and `reason` is the reason the admin gave.
    actions = {"club": ("club.delete", "club.reject"), "event": ("event.delete",), "org": ("org.delete",)}[kind]
    how_of = {"club.delete": "deleted", "club.reject": "rejected", "event.delete": "deleted", "org.delete": "deleted"}
    keys = [str(i) for i in wanted]
    rows = (await session.execute(
        sa.select(A.entity_id, A.actor_id, A.actor_name, A.actor_email, A.created_at, A.action, A.details)
        .where(A.entity_type == kind, A.entity_id.in_(keys), A.action.in_(actions))
        .distinct(A.entity_id).order_by(A.entity_id, A.created_at.desc())
    )).all() if wanted else []
    found = {r.entity_id: r for r in rows}
    purged = dict((await session.execute(
        sa.select(A.entity_id, A.created_at)
        .where(A.entity_type == kind, A.entity_id.in_(keys), A.action == f"{kind}.purge")
        .distinct(A.entity_id).order_by(A.entity_id, A.created_at.desc())
    )).all()) if wanted else {}

    def one(i: int) -> dict:
        r = found.get(str(i))
        gone = purged.get(str(i))
        return {
            "id": i,
            "deleted_by": {"id": r.actor_id, "name": r.actor_name or r.actor_email} if r else None,
            "deleted_at": r.created_at.isoformat() if r and r.created_at else None,
            # When it was deleted for good (DELETE /admin/trash/{kind}/{id}); null while it is in the Trash.
            "removed_for_good_at": gone.isoformat() if gone else None,
            "how": how_of.get(r.action) if r else None,
            "reason": ((r.details or {}).get("reason") if r else None),
        }

    return {"kind": kind, "items": [one(i) for i in wanted]}


class PurgeIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=300)


@router.delete("/trash/{kind}/{item_id}", summary="Delete a Trash item for good (owner; a reason; refused while referenced)")
async def trash_purge(kind: str, item_id: int, request: Request, session: SessionDep, user: DestroyAuth,
                      body: Optional[PurgeIn] = None,
                      reason: Optional[str] = Query(None, min_length=3, max_length=300)) -> dict:
    """Batch 22 (S5). `kind` is club, event, org or speaker. The reason may
    come in the body (`{"reason": …}`) or as `?reason=`. 404 NOT_IN_TRASH
    for a live item; 409 STILL_REFERENCED, naming the tables, while other
    records point at it. Logged as `{kind}.purge` with the reason."""
    from app.api.admin_console import trash
    from app.core.auth.permissions import MANAGE_ADMINS, can
    from app.response import CustomHTTPException

    if kind not in trash.PURGE_KINDS:
        raise CustomHTTPException(404, message="Nothing of that kind is in the Trash.", error_code="UNKNOWN_KIND")
    if not can(user, MANAGE_ADMINS):
        raise CustomHTTPException(403, message="Only an owner can delete for good.", error_code="OWNER_ONLY")
    why = " ".join(((body.reason if body else None) or reason or "").split())
    if len(why) < 3:
        raise CustomHTTPException(422, message="Say why it is being deleted for good.", error_code="REASON_REQUIRED")
    out = await trash.purge(session, user, kind, item_id, why, request)
    await session.commit()
    return out


@router.get("/trash/badges", summary="Badges in the Trash, newest first, with who deleted them (keyset)")
async def trash_badges(session: SessionDep, user: AdminAuth, before: Optional[str] = Query(None, max_length=80),
                       limit: int = Query(50, ge=1, le=200)) -> dict:
    from app.api.admin_console import trash

    return await trash.badges(session, before, limit)


@router.post("/trash/badges/{badge_id}", summary="Move a badge to the Trash (awards kept; DELETE /badges/admin/{id} deletes now)")
async def trash_badge(badge_id: int, request: Request, session: SessionDep, user: DestroyAuth) -> dict:
    from app.api.admin_console import trash

    out = await trash.trash_badge(session, user, badge_id, request)
    await session.commit()
    return out


@router.post("/trash/badges/{badge_id}/restore", summary="Restore a badge from the Trash")
async def restore_badge(badge_id: int, request: Request, session: SessionDep, user: ModerateAuth) -> dict:
    from app.api.admin_console import trash

    out = await trash.restore_badge(session, user, badge_id, request)
    await session.commit()
    return out


@router.get("/trash/speakers", summary="Speakers in the Trash, newest first, with who deleted them (keyset)")
async def trash_speakers(session: SessionDep, user: AdminAuth, before: Optional[str] = Query(None, max_length=80),
                         limit: int = Query(50, ge=1, le=200)) -> dict:
    from app.api.admin_console import trash

    return await trash.speakers(session, before, limit)


@router.post("/trash/speakers/{profile_id}", summary="Move a speaker to the Trash (hidden everywhere; restore puts it back)")
async def trash_speaker(profile_id: int, request: Request, session: SessionDep, user: DestroyAuth) -> dict:
    from app.api.admin_console import trash

    out = await trash.trash_speaker(session, user, profile_id, request)
    await session.commit()
    return out


@router.post("/trash/speakers/{profile_id}/restore", summary="Restore a speaker from the Trash")
async def restore_speaker(profile_id: int, request: Request, session: SessionDep, user: ModerateAuth) -> dict:
    from app.api.admin_console import trash

    out = await trash.restore_speaker(session, user, profile_id, request)
    await session.commit()
    return out


# ─── Moderation (batch 3): club states, paused pushes, hidden events ──────


class ClubStateIn(BaseModel):
    state: str = Field(..., pattern="^(ok|warned|blocked)$")
    # Required for warned / blocked: the club sees it.
    note: Optional[str] = Field(None, max_length=500)


class PausePushesIn(BaseModel):
    hours: int = Field(..., ge=1, le=24 * 30)
    note: Optional[str] = Field(None, max_length=300)


class HideEventIn(BaseModel):
    hidden: bool
    note: Optional[str] = Field(None, max_length=300)


@router.get("/clubs/{club_id}/moderation", summary="A club's moderation state and paused pushes")
async def club_moderation_get(session: SessionDep, admin: AdminAuth, club_id: int) -> dict:
    from app.api.admin_console import club_moderation
    from app.api.clubs.models import Clubs

    club = await session.get(Clubs, club_id)
    if club is None or club.is_deleted:
        from app.response import CustomHTTPException

        raise CustomHTTPException(404, message="Club not found", error_code="CLUB_NOT_FOUND")
    return {**club_moderation.state_out(club), "listed": bool(club.listed)}


@router.put("/clubs/{club_id}/moderation", summary="Warn, block or clear a club (audited, reversible)")
async def club_moderation_set(request: Request, session: SessionDep, admin: ModerateAuth, club_id: int, body: ClubStateIn) -> dict:
    from app.api.admin_console import club_moderation

    return await club_moderation.set_state(session, admin, club_id, body.state, body.note, request=request)


class VerifiedIn(BaseModel):
    verified: bool
    note: Optional[str] = Field(None, max_length=300)


@router.put("/clubs/{club_id}/verified", summary="Give a club the public Verified tag, or take it back (audited)")
async def club_verified_set(request: Request, session: SessionDep, admin: ModerateAuth, club_id: int, body: VerifiedIn) -> dict:
    from app.api.admin_console import club_moderation

    return await club_moderation.set_verified(session, admin, club_id, body.verified, body.note, request=request)


@router.post("/clubs/{club_id}/pushes/pause", summary="Hold a club's pushes for some hours (audited)")
async def club_pushes_pause(request: Request, session: SessionDep, admin: ModerateAuth, club_id: int, body: PausePushesIn) -> dict:
    from app.api.admin_console import club_moderation

    return await club_moderation.pause_pushes(session, admin, club_id, body.hours, body.note, request=request)


@router.post("/clubs/{club_id}/pushes/resume", summary="Let a club's pushes go again (audited)")
async def club_pushes_resume(request: Request, session: SessionDep, admin: ModerateAuth, club_id: int) -> dict:
    from app.api.admin_console import club_moderation

    return await club_moderation.resume_pushes(session, admin, club_id, request=request)


@router.put("/events/{event_id}/discovery", summary="Hide an event from discovery (or show it again) without deleting it")
async def event_discovery(request: Request, session: SessionDep, admin: ModerateAuth, event_id: int, body: HideEventIn) -> dict:
    from app.api.admin_console import club_moderation

    return await club_moderation.set_event_hidden(session, admin, event_id, body.hidden, body.note, request=request)


club_router = APIRouter(prefix="/clubs", tags=["clubs"])


@club_router.get("/moderation", summary="The platform's note to this club, if any, and whether its pushes are paused")
async def my_moderation(session: SessionDep, user: ClubAuth) -> dict:
    from app.api.admin_console import club_moderation

    return club_moderation.state_out(user.club)


# ─── One person's data, for a DPDP request (batch 3) ──────────────────────


@router.get("/users/{user_id}/data-export", summary="Everything held about one person, as NDJSON (export_data, audited)")
@limiter.limit("10/hour", key_func=account_or_address)
async def person_data_export(request: Request, session: SessionDep, admin: ExportDataAuth, user_id: int,
                             reason: str = Query(..., min_length=3, max_length=300, description="Why: the request's reference")):
    from fastapi.responses import FileResponse
    from starlette.background import BackgroundTask

    from app.api.admin_console import person_export
    from app.api.audit import service as audit
    from app.core.utils.csv_export import remove

    path, counts = await person_export.write(session, user_id)
    await audit.record(session, actor=admin, action="user.data_export", entity_type="user", entity_id=user_id,
                       summary=f"Exported all data held about user #{user_id}"[:255],
                       details={"reason": reason, "rows": sum(counts.values()), "tables": counts}, request=request)
    await session.commit()
    return FileResponse(path, media_type="application/x-ndjson", background=BackgroundTask(remove, path),
                        headers={"Content-Disposition": f'attachment; filename="person-{user_id}.ndjson"', "Cache-Control": "no-store"})


class EraseIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=300, description="Why: the DPDP request's reference")


@router.post("/users/{user_id}/erase", summary="Delete and anonymise one person on a DPDP request (destroy, audited)")
@limiter.limit("10/hour", key_func=account_or_address)
async def person_erase(request: Request, session: SessionDep, admin: DestroyAuth, user_id: int, body: EraseIn) -> dict:
    """Batch 11 (owner, 10 Dec). The account is deleted as its owner's own
    deletion does, and its registrations, requests, places in line, guest
    records, exports and the rest are anonymised; counts, amounts, check-ins
    and Razorpay ids stay. An account already deleted has its leftovers
    anonymised. Idempotent (`already: true` the second time); every run is
    audited as `user.anonymised`. 409 ADMIN_MUST_BE_REMOVED_FIRST for an
    admin, 409 CLUB_ACCOUNT for a club's own account."""
    from app.api.users import erasure

    return await erasure.admin_erase(session, user_id, admin=admin, reason=body.reason.strip(), request=request)
