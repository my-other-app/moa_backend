from uuid import UUID

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from app.api.club_domains.lookup import active_host
from app.api.clubs.models import Clubs
from app.api.deliveries import service as deliveries
from app.api.links import overview as overview_mod
from app.api.links import service
from app.api.links.schemas import LinkCreate, LinkDetail, LinkOut, LinkPatch, LinksOverview, LinksSummary
from app.api.subscriptions import gates
from app.config import settings
from app.core.auth.dependencies import ClubAuth
from app.core.rate_limit import limiter
from app.db.core import SessionDep
from app.response import CustomHTTPException

router = APIRouter()
# The short link lives at the root — "api.myotherapp.in/l/x7k2m9pq" fits on a poster.
public_router = APIRouter()


async def _club_for(session, user) -> Clubs:
    club = await session.scalar(select(Clubs).where(Clubs.user_id == user.id, Clubs.is_deleted == False))  # noqa: E712
    if club is None:
        raise CustomHTTPException(404, message="No club for this account")
    return club


def _out(link, club, event=None) -> LinkOut:
    return LinkOut(
        id=link.id, name=link.name, code=link.code, url=service.short_url(link), destination=service.destination(link, getattr(club, "slug", None), getattr(event, "slug", None)),
        utm_source=link.utm_source, utm_medium=link.utm_medium, utm_campaign=link.utm_campaign, utm_content=link.utm_content,
        clicks=0, uniques=0, conversions=0, rate=0.0, second=0, created_at=link.created_at.isoformat(), kind=link.kind or "custom",
    )


# ─── An event's links ─────────────────────────────────────────────────────


@router.get("/events/{event_id}/links", summary="Every tracking link for this event, with what it brought")
async def event_links(session: SessionDep, user: ClubAuth, event_id: int, days: int = Query(30, ge=1, le=3650)) -> LinksSummary:
    event = await deliveries.event_for_club(session, user, event_id)
    return LinksSummary(**await service.summary(session, event.club, event, days))


@router.get("/events/{event_id}/links/overview", summary="This event's links as the Tracking links page reads them")
async def event_links_overview(session: SessionDep, user: ClubAuth, event_id: int, days: int = Query(30, ge=1, le=3650)) -> LinksOverview:
    event = await deliveries.event_for_club(session, user, event_id)
    return LinksOverview(**await overview_mod.overview(session, event.club, event, days))


@router.get("/events/{event_id}/links/{link_id}/detail", summary="One of this event's links, opened further")
async def event_link_detail(session: SessionDep, user: ClubAuth, event_id: int, link_id: UUID, days: int = Query(30, ge=1, le=3650)) -> LinkDetail:
    event = await deliveries.event_for_club(session, user, event_id)
    return LinkDetail(**await overview_mod.detail(session, event.club, event, link_id, days))


@router.post("/events/{event_id}/links", summary="A new tracking link for this event", status_code=201)
async def create_event_link(session: SessionDep, user: ClubAuth, event_id: int, body: LinkCreate) -> LinkOut:
    event = await deliveries.event_for_club(session, user, event_id)
    await gates.require_feature(session, event.club_id, "links", actor=user, event=event)
    return _out(await service.create(session, event.club, event, body, user), event.club, event)


@router.patch("/events/{event_id}/links/{link_id}", summary="Rename or retag a link; its code never changes")
async def update_event_link(session: SessionDep, user: ClubAuth, event_id: int, link_id: UUID, body: LinkPatch) -> LinkOut:
    event = await deliveries.event_for_club(session, user, event_id)
    link = await service.link_for(session, event.club, event, link_id)
    return _out(await service.update(session, link, body), event.club, event)


@router.delete("/events/{event_id}/links/{link_id}", summary="Retire a link; what it already brought stays counted")
async def delete_event_link(session: SessionDep, user: ClubAuth, event_id: int, link_id: UUID) -> dict:
    event = await deliveries.event_for_club(session, user, event_id)
    await service.delete(session, await service.link_for(session, event.club, event, link_id))
    return {"deleted": True}


# ─── The club's links ─────────────────────────────────────────────────────


@router.get("/clubs/links", summary="Every tracking link to the club page, with the follows it brought")
async def club_links(session: SessionDep, user: ClubAuth, days: int = Query(30, ge=1, le=3650)) -> LinksSummary:
    club = await _club_for(session, user)
    return LinksSummary(**await service.summary(session, club, None, days))


@router.get("/clubs/links/overview", summary="Every link of the club — its page and its events — as the Tracking links page reads them")
async def club_links_overview(session: SessionDep, user: ClubAuth, days: int = Query(30, ge=1, le=3650)) -> LinksOverview:
    club = await _club_for(session, user)
    # A club whose website is up has the site's own link here, from the first look.
    if await service.site_published(session, club.id) and await service.website_link(session, club.id) is None:
        await service.ensure_website_link(session, club)
        await session.commit()
    return LinksOverview(**await overview_mod.overview(session, club, None, days))


@router.get("/clubs/links/{link_id}/detail", summary="One of the club's links, opened further")
async def club_link_detail(session: SessionDep, user: ClubAuth, link_id: UUID, days: int = Query(30, ge=1, le=3650)) -> LinkDetail:
    club = await _club_for(session, user)
    return LinkDetail(**await overview_mod.detail(session, club, None, link_id, days))


@router.post("/clubs/links", summary="A new tracking link to the club page", status_code=201)
async def create_club_link(session: SessionDep, user: ClubAuth, body: LinkCreate) -> LinkOut:
    club = await _club_for(session, user)
    await gates.require_feature(session, club.id, "links", actor=user)
    return _out(await service.create(session, club, None, body, user), club)


@router.patch("/clubs/links/{link_id}", summary="Rename or retag a club link")
async def update_club_link(session: SessionDep, user: ClubAuth, link_id: UUID, body: LinkPatch) -> LinkOut:
    club = await _club_for(session, user)
    link = await service.link_for(session, club, None, link_id)
    return _out(await service.update(session, link, body), club)


@router.delete("/clubs/links/{link_id}", summary="Retire a club link")
async def delete_club_link(session: SessionDep, user: ClubAuth, link_id: UUID) -> dict:
    club = await _club_for(session, user)
    await service.delete(session, await service.link_for(session, club, None, link_id))
    return {"deleted": True}


# ─── The short link itself ────────────────────────────────────────────────


@public_router.api_route("/e/{slug}", methods=["GET", "HEAD"], summary="An event's short address: 301 to its page (O25)")
@limiter.limit("1200/minute")
async def open_event(request: Request, session: SessionDep, slug: str = Path(..., max_length=120)) -> RedirectResponse:
    """/e/{slug} -> {PUBLIC_SITE_URL}/events/{slug}, permanently. An old slug
    goes to the event's slug now (app/api/slugs); a slug nobody has goes on
    as given (302, so a slug taken later is not cached away), and the page
    says it is not found. Nothing is counted: it is not a tracking link."""
    from sqlalchemy import select

    from app.api.events.models import Events
    from app.api.slugs import service as slugs
    from app.core import public_urls

    ref = slug.strip().lower()
    now = await session.scalar(select(Events.slug).where(slugs.event_slug_matches(ref), Events.is_deleted == False))  # noqa: E712
    if now is None:
        return RedirectResponse(public_urls.event_url(ref), status_code=302)
    return RedirectResponse(public_urls.event_url(now), status_code=301, headers={"Cache-Control": "public, max-age=3600"})


@public_router.api_route("/l/{code}", methods=["GET", "HEAD"], summary="Open a tracking link: the click is counted, then on to the page")
@limiter.limit("1200/minute")
async def open_link(request: Request, session: SessionDep, code: str) -> RedirectResponse:
    """A link preview, a crawler or a HEAD is sent on without a click being
    counted. Limited per address, generously: a poster's QR in a hall is
    many phones on one address."""
    link = await service.by_code(session, code)
    if link is None:
        # A retired or mistyped code still lands somewhere sensible.
        return RedirectResponse(settings.PUBLIC_SITE_URL, status_code=302)
    await service.record_click(session, link, request)
    # `via=l`: this opening is counted already, so the club's site does not count it again.
    site_host = await active_host(session, link.club_id) if link.kind == service.WEBSITE and link.club_id else None
    to = service.destination(link, link.club.slug if link.club else None, link.event.slug if link.event else None, site_host) + "&via=l"
    return RedirectResponse(to, status_code=302, headers={"Cache-Control": "no-store"})
