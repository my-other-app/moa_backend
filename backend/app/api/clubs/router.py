from fastapi import APIRouter, BackgroundTasks, Body, Depends, Request, UploadFile, Query, File
from sqlalchemy import select

from app.api.clubs.models import Clubs
from app.api.users.models import Users
from app.response import CustomHTTPException
from app.api.clubs.schemas import (
    ClubTeamMemberOut,
    ClubTeamMemberCreate,
    ClubTeamMemberPatch,
    ClubAdminDetailResponse,
    ClubAdminFullResponse,
    ClubCreateUpdateResponse,
    ClubFollowersListResponse,
    ClubListResponse,
    ClubPublicDetailResponse,
    ClubSocials,
    CreateClub,
    CreateClubAdmin,
    NoteCreate,
    NoteCreateUpdateResponse,
    NoteListResponse,
    ClubSocialsCreate,
    UpdateClub,
    UserClubLinkDetailResponse,
    ClubPartnerCreate,
    ClubPartnerOut,
    ClubPartnerPatch,
    FollowerProfileResponse,
    FollowIn,
)
from app.db.core import SessionDep
from app.api.clubs import events_list, followers_insights, service
from app.api.discover import geo
from app.api.audit import service as audit
from app.core.auth.dependencies import ClubAuth, DependsAuth, UserAuth, AdminAuth
from app.core.auth.permissions import ContentAuth, DestroyAuth, ModerateAuth
from app.core import jobs
from app.core.storage import formats
from app.core.rate_limit import limiter
from app.core.utils import spreadsheet
from app.core.utils.spreadsheet import FormatQuery
from app.core.response.pagination import (
    PaginatedResponse,
    PaginationParams,
    paginated_response,
)
from typing import Optional, List

from app.api.clubs.schemas import ClubEventsFigures, FollowersInsights, FollowersPage
from app.api.events.schemas import EventListResponseSelf
from app.api.clubs.notifications_router import router as notifications_router
from app.api.admin_ops.club_reject import RejectIn as RejectClubIn

router = APIRouter(prefix="/clubs")
router.include_router(notifications_router, tags=["Club Notifications"])

#: Club applications per caller. Each one makes a login and waits in the
#: admin's queue, so a script filling the queue costs a person's time to
#: clear; a real club applies once, and a committee sharing a campus address
#: still has room for a few retries.
APPLICATION_LIMIT = "5/hour;20/day"


def _applicant(request: Request) -> str:
    from app.core.net import client_address

    return client_address(request) or "unknown"


@router.post("/create", summary="create club")
@limiter.limit(APPLICATION_LIMIT, key_func=_applicant)
async def create_club(
    request: Request,
    session: SessionDep,
    background_tasks: BackgroundTasks,
    club: CreateClub = Depends(),
) -> ClubCreateUpdateResponse:
    """
    Apply for a club account. The club is unverified, and cannot sign in until
    an admin approves it.

    `requested_plan` (a public plan's key) and `requested_cycle` ('monthly' or
    'yearly') record what the club picked on the pricing page, for the admin
    and for the dashboard to preselect after approval. An unknown plan or
    cycle is dropped, not refused; neither grants or charges anything.
    """
    from app.api.subscriptions.service import requested_cycle_value, requested_plan_key

    requested_plan = await requested_plan_key(session, club.requested_plan)
    requested_cycle = requested_cycle_value(club.requested_cycle) if requested_plan else None
    application = {"application_reason": club.application_reason, "application_team": club.team_emails or None}
    club = await service.create_club(
        session,
        name=club.name,
        email=club.email,
        password=club.password,
        phone=club.phone,
        logo=club.logo,
        about=club.about,
        org_id=club.org_id,
        location_name=club.location_name,
        interest_ids=club.interest_ids,
        requested_plan=requested_plan,
        requested_cycle=requested_cycle,
        location_link=club.location_link,
        contact_phone=club.contact_phone,
        contact_email=club.contact_email,
        socials={
            "instagram": club.instagram,
            "linkedin": club.linkedin,
            "youtube": club.youtube,
            "website": club.website,
        },
    )
    for key, value in application.items():
        setattr(club, key, value)
    from app.api.admin_alerts import notify

    plan_note = f" They picked {requested_plan} ({requested_cycle or 'monthly'})." if requested_plan else ""
    await notify(
        session, "club_applied",
        title=f"New club application: {club.name}",
        body=f"{club.name} applied for a club account.{plan_note} Approve or reject it under Clubs.",
        club=club,
        data={"requested_plan": requested_plan, "requested_cycle": requested_cycle, "contact_email": club.contact_email},
    )
    await _signup_lead(session, club)
    await session.commit()
    _follow_map_link(background_tasks, club)
    return club


async def _signup_lead(session, club) -> None:
    """A club that applied by itself is a Club lead for the sales team to
    track its onboarding (app/api/leads). Never fails the application."""
    import logging

    from app.api.leads import service as leads

    try:
        async with session.begin_nested():
            await leads.on_club_signup(session, club)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("club %s: its sign-up lead couldn't be made", club.id, exc_info=True)


@router.post("/admin/create", summary="create club as admin")
async def admin_create_club(
    session: SessionDep, user: ContentAuth, club: CreateClubAdmin
) -> ClubAdminDetailResponse:
    """Create a club as an admin. A random password will be generated. The
    club is approved already, so its free trial (14 days of Pro, no card)
    starts now."""
    from app.api.subscriptions import service as subscriptions

    created = await service.create_club(
        session,
        name=club.name,
        email=club.email,
        is_admin_created=True,
    )
    await subscriptions.start_free_trial(session, created.id)
    await session.commit()
    return await service.club_for_answer(session, created.id)


@router.get("/overview", summary="Everything the club dashboard shows")
async def club_overview(
    session: SessionDep,
    user: ClubAuth,
    days: int = Query(30, ge=1, le=365, description="Window length in days"),
) -> dict:
    """
    One response for the whole dashboard, so every figure on the screen
    describes the same moment. Assembled from eight calls, a registration
    count from one second can sit beside a revenue total from another and the
    pair will not add up.
    """
    from app.api.clubs import overview as overview_service

    club = (
        await session.execute(select(Clubs).where(Clubs.user_id == user.id))
    ).scalar_one_or_none()
    if not club:
        raise CustomHTTPException(status_code=404, message="No club for this account")

    return await overview_service.get_club_overview(session, club, days=days)


@router.get("/admin/list", summary="list all clubs (admin)")
async def list_all_clubs_admin(
    request: Request,
    session: SessionDep,
    user: AdminAuth,
    pagination: PaginationParams,
    search: Optional[str] = Query(None, description="Search by club name"),
    org_id: Optional[int] = Query(None, description="Filter by organization"),
    is_verified: Optional[bool] = Query(None, description="Approved clubs only"),
    sort: Optional[str] = Query(None, description="created, name or followers"),
    order: Optional[str] = Query(None, description="asc or desc"),
    paying: Optional[bool] = Query(None, description="Clubs paying for a plan now (true) or not (false)"),
    moderation: Optional[str] = Query(None, pattern="^(ok|warned|blocked)$", description="Only clubs in this moderation state"),
) -> PaginatedResponse[ClubAdminDetailResponse]:
    """
    List all clubs for an admin.

    `org_id` is here so an organisation's page can show its clubs including
    the unverified ones -- the public /clubs/list filter hides those, which
    are exactly the ones an admin needs to see.
    """
    clubs = await service.get_all_clubs(
        session,
        org_id=org_id,
        limit=pagination.limit,
        offset=pagination.offset,
        search=search,
        include_unverified=True,
        is_verified=is_verified,
        sort=sort,
        order=order,
        with_admin_fields=True,
        paying=paying,
        moderation=moderation,
    )
    clubs, total = clubs
    page = paginated_response(
        clubs, request, schema=ClubAdminDetailResponse, total=total
    )
    from app.api.admin_console import club_plans

    plans = await club_plans.current_plans(session, [c.id for c in page.items])
    # Batch 21 (admin CLL1): each club's unpublished drafts, one grouped count.
    from sqlalchemy import func as sa_func

    from app.api.closeout.models import EventStatus
    from app.api.events.models import Events as _Events

    ids = [c.id for c in page.items]
    drafts = dict((await session.execute(
        select(_Events.club_id, sa_func.count()).where(_Events.club_id.in_(ids), _Events.is_deleted == False, _Events.lifecycle == EventStatus.draft)  # noqa: E712
        .group_by(_Events.club_id)
    )).all()) if ids else {}
    for item in page.items:
        item.plan = plans.get(item.id)
        item.draft_events_count = int(drafts.get(item.id, 0))
    return page


@router.post("/{club_id}/approve", summary="Approve a pending club (admin)")
async def approve_club_endpoint(
    club_id: int,
    session: SessionDep,
    user: ModerateAuth,
    request: Request = None,
) -> ClubAdminDetailResponse:
    """Approve a club. The first approval emails the club's sign-in address
    that it can now log in (a job after the answer; a mail that fails is logged),
    and starts its free trial: 14 days of Pro, no card. At approval rather
    than at the application, so no trial day is spent waiting to be let in."""
    from app.api.subscriptions import service as subscriptions

    was_verified = await session.scalar(select(Clubs.is_verified).where(Clubs.id == club_id))
    club = await service.approve_club(session, club_id)
    if was_verified is False:
        await subscriptions.start_free_trial(session, club.id)
        owner_email = await session.scalar(select(Users.email).where(Users.id == club.user_id))
        if owner_email:
            # A job, committed with the audit line below.
            await jobs.enqueue(session, "clubs.approved_email", {"to": owner_email, "club_name": club.name}, dedupe_key=f"clubs:approved:{club.id}")
    await audit.record(
        session,
        actor=user,
        action="club.approve",
        entity_type="club",
        entity_id=club_id,
        summary=f"Approved club “{club.name}”",
        request=request,
    )
    await session.commit()
    return club


@router.post("/{club_id}/reject", summary="Reject a pending club, with a reason the applicant is mailed (admin)")
async def reject_club_endpoint(
    club_id: int, session: SessionDep, user: ModerateAuth, request: Request = None,
    body: Optional[RejectClubIn] = None,
) -> ClubAdminDetailResponse:
    """A pending application is a moderator's to turn down, and its sign-in
    address is told why (app.api.admin_ops.club_reject). A club approved
    already is deleted by this, which needs DESTROY, and is not mailed."""
    from app.api.admin_ops import club_reject
    from app.core.auth.permissions import DESTROY, can

    was_verified = await session.scalar(select(Clubs.is_verified).where(Clubs.id == club_id))
    if was_verified and not can(user, DESTROY):
        raise CustomHTTPException(403, message="Your admin role cannot destroy", error_code="INSUFFICIENT_ADMIN_ROLE")
    reason = ((body.reason if body else None) or "").strip() or None
    club = await service.reject_club(session, club_id)
    mailed = await club_reject.tell_applicant(session, club, reason) if was_verified is False else False
    await audit.record(
        session,
        actor=user,
        action="club.reject",
        entity_type="club",
        entity_id=club_id,
        summary=f"Rejected club “{club.name}” (soft-deleted)",
        details={"reason": reason, "applicant_mailed": mailed, "was_approved": bool(was_verified)},
        request=request,
    )
    await session.commit()
    return club


def _follow_map_link(background_tasks: BackgroundTasks, club) -> None:
    """A club still without a point is placed after the answer: its short map
    link (maps.app.goo.gl…) followed, or else its place's words geocoded."""
    if geo.needs_locating(club):
        background_tasks.add_task(geo.locate_and_store, "club", club.id)


@router.put("/update", summary="update club")
async def update_club(
    session: SessionDep, user: ClubAuth, background_tasks: BackgroundTasks, club: UpdateClub = Depends()
) -> ClubCreateUpdateResponse:
    club.name = user.club.name  # the name is not the club's to change here
    club = await service.update_club(session=session, club_id=user.club.id, club=club)
    _follow_map_link(background_tasks, club)
    return club


@router.get("/list", summary="get all clubs")
async def get_all_clubs(
    request: Request,
    pagination: PaginationParams,
    session: SessionDep,
    user: DependsAuth,
    org_id: Optional[int] = Query(None),
    is_following: Optional[bool] = Query(None),
    is_pinned: Optional[bool] = Query(None),
    is_hidden: Optional[bool] = Query(None),
    interest_ids: Optional[str] = Query(None),
    search: Optional[str] = Query(None, description="Search by club name"),
) -> PaginatedResponse[ClubListResponse]:
    """List clubs with optional filters and search."""
    try:
        interest_ids = [int(i) for i in (interest_ids.split(",") if interest_ids else [])]
    except ValueError:
        raise CustomHTTPException(422, message="interest_ids must be numbers separated by commas")
    clubs = await service.get_all_clubs(
        session=session,
        user_id=user.id if user else None,
        org_id=org_id,
        limit=pagination.limit,
        offset=pagination.offset,
        is_following=is_following,
        interest_ids=interest_ids,
        is_pinned=is_pinned,
        is_hidden=is_hidden,
        search=search,
    )
    clubs, total = clubs
    return paginated_response(clubs, request, schema=ClubListResponse, total=total)


@router.get("/info/{club_id}", summary="get club info")
async def get_club_details_endpoint(
    club_id: int, session: SessionDep, user: DependsAuth
) -> ClubPublicDetailResponse:
    """Get detailed information about a club."""
    return await service.get_club_details(
        session=session,
        club_id=club_id,
        user_id=user.id if user else None,
    )


@router.get("/info", summary="get club info (self)")
async def get_club_details_self_endpoint(
    session: SessionDep, user: ClubAuth
) -> ClubPublicDetailResponse:
    """Get detailed information about a club."""
    return await service.get_club_details(
        session=session,
        club_id=user.club.id,
        user_id=user.id if user else None,
        enforce_visibility=False,
    )


@router.post("/socials")
async def create_club_socials(
    socials: ClubSocialsCreate,
    session: SessionDep,
    user: ClubAuth,
) -> ClubSocials:
    """Create club social links."""
    return await service.create_or_update_club_socials(
        session, club_id=user.club.id, socials=socials
    )


@router.post("/notes/create", summary="Create note")
async def create_note(
    session: SessionDep, user: ClubAuth, note: NoteCreate
) -> NoteCreateUpdateResponse:
    return await service.create_note(
        session, club_id=user.club.id, user_id=user.id, title=note.title, note=note.note
    )


@router.get("/notes/list/{club_id}", summary="list notes")
async def list_notes(
    request: Request,
    club_id: int,
    session: SessionDep,
    pagination: PaginationParams,
    user: DependsAuth,
) -> PaginatedResponse[NoteListResponse]:
    query = await service.list_notes(
        session, club_id=club_id, limit=pagination.limit, offset=pagination.offset
    )
    return paginated_response(query, request=request, schema=NoteListResponse)


@router.get("/notes/list", summary="list notes (self)")
async def list_notes_self(
    request: Request, session: SessionDep, pagination: PaginationParams, user: ClubAuth
) -> PaginatedResponse[NoteListResponse]:
    # The page asked for: this ignored limit and offset, so a club with more
    # than ten notes never saw its older ones.
    query = await service.list_notes(session, club_id=user.club.id, limit=pagination.limit, offset=pagination.offset)
    return paginated_response(query, request=request, schema=NoteListResponse)


@router.post("/follow/{club_id}", summary="follow club")
async def follow_club(
    club_id: int, session: SessionDep, user: UserAuth,
    ref: str | None = Query(None, max_length=16, description="A tracking link's code, so the follow is credited to it"),
    body: FollowIn | None = Body(None),
) -> UserClubLinkDetailResponse:
    """`{"club_updates_whatsapp": true}`: "Get updates from <club> on WhatsApp"
    ticked as they follow (app/api/club_whatsapp/consent.py) -- kept even when
    they already follow, which then answers the follow as it stands; false
    takes it back; left out, nothing changes."""
    wanted = body.club_updates_whatsapp if body is not None else None
    if wanted is None:
        return await service.follow_club(session, club_id, user.id, tracking_ref=ref)
    from app.api.club_whatsapp import consent

    try:
        follow = await service.follow_club(session, club_id, user.id, tracking_ref=ref)
    except CustomHTTPException as exc:
        if exc.status_code != 409:
            raise
        follow = await service.following_row(session, club_id, user.id)
        if follow is None:
            raise
    await consent.from_follow(session, club_id, user, wanted)
    return follow


@router.post("/unfollow/{club_id}", summary="un follow club")
async def unfollow_club(
    club_id: int, session: SessionDep, user: UserAuth
) -> UserClubLinkDetailResponse:
    """Their yes to the club's updates on WhatsApp goes with the follow."""
    follow = await service.unfollow_club(session, club_id, user.id)
    from app.api.club_whatsapp import consent

    if await consent.on_unfollow(session, club_id, user.id):
        await session.commit()
    return follow


@router.post("/pin/{club_id}")
async def toggle_pin_club_endpoint(
    club_id: int,
    session: SessionDep,
    user: UserAuth,
):
    """Toggle pin status for a club."""
    return await service.toggle_pin_club(
        session=session,
        club_id=club_id,
        user_id=user.id,
    )


@router.post("/hide/{club_id}")
async def toggle_hide_club_endpoint(
    club_id: int,
    session: SessionDep,
    user: UserAuth,
):
    """Toggle hide status for a club."""
    return await service.toggle_hide_club(
        session=session,
        club_id=club_id,
        user_id=user.id,
    )


@router.get("/followers/list", summary="The club's followers, with what each did with the club")
async def list_followers_page(
    session: SessionDep,
    user: ClubAuth,
    pagination: PaginationParams,
    segment: str = Query("all", description="all · new · regulars · once · never · quiet"),
    sort: str = Query("newest", description="newest · oldest · active · name"),
    search: Optional[str] = Query(None, max_length=80),
    after: Optional[str] = Query(None, max_length=200, description="From `next_after` (newest/oldest only): the page after a follower; offset is then ignored"),
) -> FollowersPage:
    if segment not in followers_insights.SEGMENTS or sort not in followers_insights.SORTS:
        raise CustomHTTPException(422, message="Unknown segment or sort.")
    limit = pagination.limit - 1  # PaginationParams asks for one more than the page
    items, total, counts, next_after = await followers_insights.list_followers(
        session, user.club.id, segment=segment, search=search, sort=sort, limit=limit, offset=pagination.offset, after=after,
    )
    return FollowersPage(items=items, total=total, limit=limit, offset=0 if after else pagination.offset, counts=counts, next_after=next_after)


@router.get("/followers/insights", summary="The audience above the list: growth, who turns up, where from, what they care about")
async def followers_insights_endpoint(session: SessionDep, user: ClubAuth) -> FollowersInsights:
    return FollowersInsights(**await followers_insights.insights(session, user.club.id))


@router.get("/followers/export.csv", summary="The followers in a segment, as a spreadsheet (CSV or Excel)")
async def followers_export(session: SessionDep, user: ClubAuth, segment: str = Query("all"), fmt: FormatQuery = "csv"):
    if segment not in followers_insights.SEGMENTS:
        raise CustomHTTPException(422, message="Unknown segment.")
    if fmt == "xlsx":
        path = await followers_insights.export_xlsx(session, user.club.id, segment=segment)
        return spreadsheet.xlsx_response(path, f"followers-{segment}.xlsx")
    from app.core.utils import csv_export

    path = await followers_insights.export_csv(session, user.club.id, segment=segment)
    return csv_export.csv_response(path, f"followers-{segment}.csv")


@router.get("/followers/{club_id}")
async def list_club_followers_endpoint(
    request: Request,
    club_id: int,
    pagination: PaginationParams,
    session: SessionDep,
    user: DependsAuth,
    after: Optional[str] = Query(None, max_length=200, description="From `next`: the page after a follower (offset is then ignored)"),
) -> PaginatedResponse[ClubFollowersListResponse]:
    """List followers of a club, newest first, with how many there are in
    all. `next` carries `after=` (a keyset cursor), so a deep page is a range
    of the club's follower index rather than a walk past every follower
    before it.

    The club's own (its account, or its team), or a platform admin: any
    signed-in account -- a guest token from a public registration included --
    could page through any club's followers by name and photo."""
    from urllib.parse import urlencode

    from app.api.events.access import is_admin_user

    own = getattr(user, "club", None)
    if not is_admin_user(user) and (own is None or own.id != club_id):
        raise CustomHTTPException(status_code=403, message="Not your club")

    limit = pagination.limit - 1  # PaginationParams asks for one more than the page
    rows, _ = await service.list_club_followers(session=session, club_id=club_id, limit=limit + 1, offset=pagination.offset, after=after)
    total = await service.count_club_followers(session=session, club_id=club_id)
    page = rows[:limit]
    next_url = None
    if len(rows) > limit and page:
        cursor = service.followers_cursor(page[-1])
        params = {k: v for k, v in request.query_params.items() if k not in ("offset", "after")}
        next_url = f"{request.url.path}?{urlencode({**params, 'after': cursor})}"
    return PaginatedResponse[ClubFollowersListResponse](
        limit=limit, offset=pagination.offset if after is None else 0, total=total, next=next_url,
        items=[ClubFollowersListResponse.model_validate(r) for r in page],
    )


@router.get("/followers/{club_id}/{user_id}", summary="One follower: who they are and what they did with the club")
async def follower_profile_endpoint(session: SessionDep, user: ClubAuth, club_id: int, user_id: int) -> FollowerProfileResponse:
    if user.club is None or user.club.id != club_id:
        raise CustomHTTPException(status_code=403, message="Not your club")
    return FollowerProfileResponse(**await service.follower_profile(session, club_id, user_id))


@router.put("/logo")
async def update_club_logo(
    session: SessionDep,
    user: ClubAuth,
    logo: UploadFile = File(...),
):
    """Update club logo."""
    # The part's type only rules out what says it is something else (a HEIC
    # can come with none); the column reads the bytes (storage.formats).
    if not formats.may_be_picture(logo.content_type):
        raise CustomHTTPException(422, message=f"The logo must be a picture: {formats.WORKS}.")

    return await service.update_club_logo(session, club_id=user.club.id, logo=logo)


@router.put("/cover", summary="The banner across the top of the club page")
async def update_club_cover(session: SessionDep, user: ClubAuth, cover: UploadFile = File(...)):
    if not formats.may_be_picture(cover.content_type):
        raise CustomHTTPException(422, message=f"The cover must be a picture: {formats.WORKS}.")
    return await service.update_club_cover(session, club_id=user.club.id, cover=cover)


# ─── Partners ─────────────────────────────────────────────────────────────


@router.get("/partners", summary="The club's year-round partners")
async def list_partners(session: SessionDep, user: ClubAuth) -> list[ClubPartnerOut]:
    return [ClubPartnerOut(**service._partner_out(p)) for p in await service.list_partners(session, user.club.id)]


@router.post("/partners", summary="Add a partner", status_code=201)
async def create_partner(session: SessionDep, user: ClubAuth, body: ClubPartnerCreate) -> ClubPartnerOut:
    return ClubPartnerOut(**await service.create_partner(session, user.club.id, body.name, body.role, body.since))


@router.patch("/partners/{partner_id}", summary="Correct a partner")
async def update_partner(session: SessionDep, user: ClubAuth, partner_id: int, body: ClubPartnerPatch) -> ClubPartnerOut:
    p = await service.partner_for(session, user.club.id, partner_id)
    return ClubPartnerOut(**await service.update_partner(session, p, body.model_dump(exclude_unset=True)))


@router.put("/partners/{partner_id}/logo", summary="A partner's logo")
async def update_partner_logo(session: SessionDep, user: ClubAuth, partner_id: int, logo: UploadFile = File(...)) -> ClubPartnerOut:
    if not formats.may_be_picture(logo.content_type):
        raise CustomHTTPException(422, message=f"The logo must be a picture: {formats.WORKS}.")
    p = await service.partner_for(session, user.club.id, partner_id)
    return ClubPartnerOut(**await service.update_partner_logo(session, p, logo))


# ─── The team ────────────────────────────────────────────────────────────


@router.get("/team", summary="The people who run the club")
async def list_team(session: SessionDep, user: ClubAuth) -> list[ClubTeamMemberOut]:
    return [ClubTeamMemberOut(**service._member_out(m)) for m in await service.list_team(session, user.club.id)]


@router.post("/team", summary="Add a team member", status_code=201)
async def create_member(session: SessionDep, user: ClubAuth, body: ClubTeamMemberCreate) -> ClubTeamMemberOut:
    return ClubTeamMemberOut(**await service.create_member(session, user.club.id, body.model_dump()))


@router.patch("/team/{member_id}", summary="Correct a team member")
async def update_member(session: SessionDep, user: ClubAuth, member_id: int, body: ClubTeamMemberPatch) -> ClubTeamMemberOut:
    m = await service.member_for(session, user.club.id, member_id)
    return ClubTeamMemberOut(**await service.update_member(session, m, body.model_dump(exclude_unset=True)))


@router.put("/team/{member_id}/photo", summary="A team member's photo")
async def update_member_photo(session: SessionDep, user: ClubAuth, member_id: int, photo: UploadFile = File(...)) -> ClubTeamMemberOut:
    if not formats.may_be_picture(photo.content_type):
        raise CustomHTTPException(422, message=f"The photo must be a picture: {formats.WORKS}.")
    m = await service.member_for(session, user.club.id, member_id)
    return ClubTeamMemberOut(**await service.update_member_photo(session, m, photo))


@router.delete("/team/{member_id}", summary="Remove a team member")
async def delete_member(session: SessionDep, user: ClubAuth, member_id: int) -> dict:
    await service.delete_member(session, await service.member_for(session, user.club.id, member_id))
    return {"deleted": True}


@router.delete("/partners/{partner_id}", summary="Remove a partner")
async def delete_partner(session: SessionDep, user: ClubAuth, partner_id: int) -> dict:
    await service.delete_partner(session, await service.partner_for(session, user.club.id, partner_id))
    return {"deleted": True}


@router.get("/events/figures", summary="The season above the events list: upcoming, registered, collected, what waits")
async def get_club_events_figures(session: SessionDep, user: ClubAuth) -> ClubEventsFigures:
    return ClubEventsFigures(**await events_list.figures(session, user.club.id))


@router.get("/events/list", summary="Get all events of a club")
async def get_club_events(
    request: Request,
    pagination: PaginationParams,
    session: SessionDep,
    user: ClubAuth,
    is_ended: Optional[bool] = Query(None, description="Older switch: past (true) or upcoming (false)"),
    scope: str = Query("all", description="upcoming · now · draft · past · all"),
    sort: Optional[str] = Query(None, description="soonest · latest · registered · viewed"),
    search: Optional[str] = Query(None, description="Search by event name"),
    role: str = Query("all", description="all · hosted · cohosted (app/api/cohosts)"),
) -> PaginatedResponse[EventListResponseSelf]:
    """List events with optional filters: the club's own and those it co-hosts,
    each row saying which (`viewer_role`) with its host (`club`) and co-hosts."""
    if scope not in events_list.SCOPES or (sort is not None and sort not in events_list.SORTS) or role not in events_list.ROLES:
        raise CustomHTTPException(422, message="Unknown scope, sort or role.")
    events, total = await events_list.list_events(
        session, user.club.id, scope=scope, sort=sort, search=search, limit=pagination.limit, offset=pagination.offset, is_ended=is_ended, role=role,
    )
    return paginated_response(events, request, schema=EventListResponseSelf, total=total)


@router.get("/{club_id}/events", summary="Get public events of a club")
async def get_club_events_public(
    club_id: int,
    request: Request,
    pagination: PaginationParams,
    session: SessionDep,
    user: DependsAuth,
    is_ended: Optional[bool] = Query(None, description="Filter by past (true) or upcoming (false) events"),
    search: Optional[str] = Query(None, description="Search by event name"),
) -> PaginatedResponse[EventListResponseSelf]:
    """List public events of a club with optional filters."""
    events, total = await service.get_club_events(
        session=session,
        club_id=club_id,
        limit=pagination.limit,
        offset=pagination.offset,
        is_ended=is_ended,
        search=search,
    )
    return paginated_response(events, request, schema=EventListResponseSelf, total=total)


# ---------------------------------------------------------------------------
# Admin: one club in full, and editing it.
#
# Declared after /admin/list and /admin/create so those literal paths keep
# priority over /admin/{club_id}.
# ---------------------------------------------------------------------------


@router.get("/admin/{club_id}", summary="Get one club in full (admin)")
async def get_club_admin_detail_endpoint(
    club_id: int, session: SessionDep, user: AdminAuth
) -> ClubAdminFullResponse:
    """
    Unlike /clubs/info/{id}, this does not require the club to be verified.
    A pending club is exactly the one an admin needs to look at before
    deciding whether to approve it, and the public endpoint 404s on it.
    """
    return await service.get_club_admin_detail(session, club_id)


@router.put("/admin/{club_id}", summary="Update any club (admin)")
async def update_club_admin(
    club_id: int,
    session: SessionDep,
    user: ContentAuth,
    background_tasks: BackgroundTasks,
    club: UpdateClub = Depends(),
    request: Request = None,
) -> ClubCreateUpdateResponse:
    """
    PUT /clubs/update only ever edits the caller's own club, so an admin had
    no way to correct a club's details. Same handler underneath, with the id
    taken from the path.

    Note it assigns every column from the request and clears the interest
    links before re-adding what it was sent, so callers must send the full
    record rather than a patch.
    """
    updated = await service.update_club(session=session, club_id=club_id, club=club)
    _follow_map_link(background_tasks, updated)
    await audit.record(
        session,
        actor=user,
        action="club.update",
        entity_type="club",
        entity_id=club_id,
        summary=f"Edited club “{updated.name}”",
        request=request,
    )
    await session.commit()
    return updated


@router.delete("/admin/{club_id}", summary="Delete a club (admin)")
async def delete_club_admin(
    club_id: int, session: SessionDep, user: DestroyAuth, request: Request = None
) -> ClubAdminDetailResponse:
    club = await service.delete_club(session, club_id)
    await audit.record(
        session,
        actor=user,
        action="club.delete",
        entity_type="club",
        entity_id=club_id,
        summary=f"Deleted club “{club.name}”",
        request=request,
    )
    await session.commit()
    return club


@router.get("/admin/deleted/list", summary="Deleted clubs (admin)")
async def list_deleted_clubs_admin(
    request: Request,
    session: SessionDep,
    pagination: PaginationParams,
    user: AdminAuth,
) -> PaginatedResponse[ClubAdminDetailResponse]:
    """Declared under /admin/deleted so it cannot collide with /admin/{club_id}."""
    clubs, total = await service.list_deleted_clubs(
        session, limit=pagination.limit, offset=pagination.offset
    )
    return paginated_response(
        clubs, request, schema=ClubAdminDetailResponse, total=total
    )


@router.post("/admin/{club_id}/restore", summary="Restore a deleted club (admin)")
async def restore_club_admin(
    club_id: int, session: SessionDep, user: ModerateAuth, request: Request = None
) -> ClubAdminDetailResponse:
    club = await service.restore_club(session, club_id)
    await audit.record(
        session,
        actor=user,
        action="club.restore",
        entity_type="club",
        entity_id=club_id,
        summary=f"Restored club “{club.name}”",
        request=request,
    )
    await session.commit()
    return club
