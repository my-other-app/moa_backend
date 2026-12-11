from uuid import UUID
from fastapi import APIRouter, Query
from app.response import CustomHTTPException
from app.api.auth.router import router as auth_router
from app.api.orgs.router import router as org_router
from app.api.users.router import admin_router as user_admin_router, router as user_router
from app.api.clubs.router import router as club_router
from app.api.events.router import router as events_router
from app.api.event_designs.router import router as event_designs_router
from app.api.guest_posters.organiser import router as guest_posters_organiser_router
from app.api.guest_posters.router import router as guest_posters_router
from app.api.referrals.router import router as referrals_router
from app.api.deliveries.router import router as deliveries_router
from app.api.certificates.router import public_router as verify_router, router as certificates_router
from app.api.checkins.router import router as checkins_router
from app.api.idcards.router import router as idcards_router
from app.api.people.router import router as people_router
from app.api.kiosk.router import admin_router as kiosks_admin_router, kiosk_router, self_router
from app.api.agenda.router import router as agenda_router
from app.api.organisers.router import router as organisers_router
from app.api.event_partners.router import router as event_partners_router
from app.api.cohosts.router import club_router as cohost_invitations_router, router as cohosts_router
from app.api.merch.router import router as merch_router, gate_router as merch_gate_router
from app.api.games.admin import router as games_admin_router
from app.api.games.organiser import router as games_organiser_router
from app.api.games.router import router as games_router
from app.api.quests.router import gate_router as quests_gate_router, public_router as quests_public_router, router as quests_router
from app.api.closeout.router import router as closeout_router
from app.api.hooks.router import router as hooks_router
from app.api.contacts.router import router as contacts_router
from app.api.club_ops.router import auth_router as club_password_router, router as club_ops_router
from app.api.events.duplicate_router import router as duplicate_router
from app.api.admission.router import router as admission_router
from app.api.analytics.router import router as analytics_router
from app.api.club_designs.router import router as club_designs_router
from app.api.doc_presets.router import router as doc_presets_router
from app.api.finance.router import router as finance_router
from app.api.club_balance.router import club_router as club_payouts_router
from app.api.security.router import router as security_router
from app.api.threads.router import public_router as threads_public_router, router as threads_router
from app.api.reports.router import (
    admin_router as reports_admin_router,
    blocks_router as user_blocks_router,
    router as reports_router,
)
from app.api.live.router import public_router as live_public_router, router as live_router
from app.api.competitions.router import public_router as competition_public_router, router as competition_router
from app.api.sites.router import public_router as sites_public_router, router as sites_router
from app.api.club_domains.router import (
    admin_router as club_domains_admin_router,
    public_router as club_domains_public_router,
    router as club_domains_router,
)
from app.api.club_access.router import router as club_access_router
from app.api.mcp.router import club_router as mcp_club_router
from app.api.partner.admin_router import router as partner_admin_router
from app.api.partner.club_router import router as partner_club_router
from app.api.partner.developers_router import router as partner_developers_router
from app.api.store.router import club_router as store_club_router, public_router as store_public_router, router as store_router
from app.api.links.router import router as links_router
from app.api.ticketing.router import public_router as ticketing_public_router, router as ticketing_router
from app.api.approvals.router import public_router as approvals_public_router, router as approvals_router
from app.api.missing_answers.router import router as missing_answers_router
from app.api.ticket_cancel.router import club_router as ticket_cancel_club_router, router as ticket_cancel_router
from app.api.ticket_transfer.router import club_router as ticket_transfer_club_router, router as ticket_transfer_router
from app.api.saved_events.router import router as saved_events_router
from app.api.event_faq.router import router as event_faq_router
from app.api.event_alerts.router import router as event_alerts_router, user_router as event_alerts_user_router
from app.api.club_optouts.router import router as club_optouts_router
from app.api.saved_searches.router import router as saved_searches_router
from app.api.guidelines.router import router as guidelines_router
from app.api.data_exports.router import router as data_exports_router
from app.api.speakers.admin import router as speakers_admin_router
from app.api.speakers.club import router as speakers_club_router
from app.api.speakers.public import router as speakers_public_router
from app.api.discover.router import admin_router as discover_admin_router, router as discover_router
from app.api.emails.router import (
    library_router as email_library_router,
    messages_router,
    public_router as files_router,
    router as emails_router,
)
from app.api.interests.router import router as interests_router
from app.api.home.router import router as home_router
from app.api.notifications.router import router as notifications_router
from app.api.payments.router import router as payments_router
from app.api.payment_gateways.router import (
    admin_router as payment_gateways_admin_router,
    club_router as payment_gateways_club_router,
)
from app.api.ticket_templates.router import router as ticket_templates_router
from app.api.club_whatsapp.reach_router import (
    admin_router as club_whatsapp_reach_admin_router,
    club_router as club_whatsapp_reach_club_router,
)
from app.api.club_whatsapp.router import (
    admin_router as club_whatsapp_admin_router,
    club_router as club_whatsapp_club_router,
    hook_router as club_whatsapp_hook_router,
)
from app.api.club_whatsapp.inbox_router import router as club_whatsapp_inbox_router
from app.api.platform_mail.router import router as platform_mail_router
from app.api.platform_whatsapp.router import router as platform_whatsapp_router
from app.api.club_mailbox.router import (
    admin_router as club_mailbox_admin_router,
    club_router as club_mailbox_club_router,
    hook_router as club_mailbox_hook_router,
)
from app.api.ai.router import club_router as ai_club_router, event_router as ai_event_router
from app.api.badges.router import router as badges_router
from app.api.audit.router import router as audit_router
from app.api.admin_alerts.router import router as admin_alerts_router
from app.api.club_alerts.router import router as club_alerts_router
from app.api.social.router import (
    club_router as social_club_router,
    events_public_router as social_events_router,
    public_router as social_public_router,
)
from app.api.webhooks_out.router import admin_router as webhooks_admin_router
from app.api.webhooks_out.router import club_router as webhooks_club_router
from app.api.message_quota.router import admin_router as message_quota_admin_router
from app.api.message_quota.router import club_router as message_quota_club_router
from app.api.message_quota.router import public_router as message_credits_public_router
from app.api.health import admin_router as admin_jobs_router
from app.api.admin_ops.router import router as admin_ops_router
from app.api.admin_console.router import club_router as admin_console_club_router
from app.api.admin_console.router import router as admin_console_router
from app.api.support.admin_router import router as support_admin_router
from app.api.support.public_router import router as support_public_router
from app.api.leads.router import public_router as leads_public_router, router as leads_admin_router
from app.api.backups.router import router as backups_router
from app.api.subscriptions.router import (
    admin_router as subscriptions_admin_router,
    club_router as subscriptions_club_router,
    public_router as subscriptions_public_router,
)
from app.api import admin_overview
from app.api.certificate_templates.router import router as certificate_templates_router
from app.api.slugs.router import router as slugs_admin_router
from app.api import service
from app.api.schemas import BackgroundTaskLogResponseSchema
from app.db.core import SessionDep
from app.core.auth.dependencies import AdminAuth

api_router = APIRouter(
    prefix="/api/v1",
    responses={404: {"description": "Not found"}},
)

api_router.include_router(router=auth_router, tags=["auth"])
api_router.include_router(router=org_router, tags=["organization"])
api_router.include_router(router=user_router, tags=["user"])
api_router.include_router(router=user_admin_router)
# Co-hosted events (app/api/cohosts): before the clubs' routes, so /clubs/cohosts/... is never read as a club id.
api_router.include_router(router=cohosts_router, tags=["cohosts"])
api_router.include_router(router=cohost_invitations_router, tags=["cohosts"])
api_router.include_router(router=analytics_router, tags=["analytics"])
api_router.include_router(router=club_designs_router, tags=["club-designs"])
api_router.include_router(router=doc_presets_router)
api_router.include_router(router=links_router, tags=["tracking-links"])
api_router.include_router(router=discover_router, tags=["discover"])
api_router.include_router(router=discover_admin_router, tags=["discover"])
api_router.include_router(router=finance_router, tags=["finance"])
api_router.include_router(router=club_payouts_router)
# A club's mailbox (app/api/club_mailbox): before the threads' public
# /clubs/{club_id}/threads, which would otherwise take /clubs/mailbox/threads,
# and before club_router.
api_router.include_router(router=club_mailbox_club_router)
api_router.include_router(router=club_mailbox_admin_router)
api_router.include_router(router=club_mailbox_hook_router)
# The platform's own inbox in the admin portal (app/api/platform_mail).
api_router.include_router(router=platform_mail_router)
# The admin WhatsApp inbox for the platform's own number (app/api/platform_whatsapp).
api_router.include_router(router=platform_whatsapp_router)
api_router.include_router(router=threads_router, tags=["threads"])
api_router.include_router(router=security_router, tags=["security"])
api_router.include_router(router=threads_public_router, tags=["threads"])
api_router.include_router(router=reports_router)
api_router.include_router(router=user_blocks_router)
api_router.include_router(router=reports_admin_router)
api_router.include_router(router=live_router, tags=["live"])
api_router.include_router(router=live_public_router, tags=["live"])
api_router.include_router(router=competition_router, tags=["competition"])
api_router.include_router(router=competition_public_router, tags=["competition"])
# Before the site's public router: /sites/resolve would otherwise be read as /sites/{slug}.
api_router.include_router(router=club_domains_router)
api_router.include_router(router=club_domains_public_router)
api_router.include_router(router=club_domains_admin_router)
api_router.include_router(router=sites_router, tags=["site"])
api_router.include_router(router=sites_public_router, tags=["site"])
# Before club_router: /clubs/access would otherwise be read as /clubs/{club_id}.
api_router.include_router(router=club_access_router, tags=["club-access"])
# The speakers directory (app/api/speakers): /clubs/speakers before club_router too.
api_router.include_router(router=speakers_club_router)
api_router.include_router(router=speakers_admin_router)
api_router.include_router(router=speakers_public_router)
# Before club_router too: /clubs/connected-apps and /clubs/pending-actions are literal paths.
api_router.include_router(router=mcp_club_router)
# The Integrations API's dashboard sides (app/api/partner): /clubs/integrations/...
# before club_router too, and the admin's /admin/integrations/....
api_router.include_router(router=partner_club_router)
api_router.include_router(router=partner_admin_router)
# The website's check of a private developer-docs link: /developers/access (in no schema).
api_router.include_router(router=partner_developers_router)
# Before club_router too: /clubs/payments/gateway is a literal path.
api_router.include_router(router=payment_gateways_club_router)
# A club's own WhatsApp number (app/api/club_whatsapp): /clubs/whatsapp/... before club_router.
# Its routing by kind, spend, broadcasts and Connect with Meta: before the
# admin's /admin/club-whatsapp/{club_id}, which would take /fallbacks.
api_router.include_router(router=club_whatsapp_reach_club_router)
api_router.include_router(router=club_whatsapp_reach_admin_router)
api_router.include_router(router=club_whatsapp_club_router)
api_router.include_router(router=club_whatsapp_inbox_router)
api_router.include_router(router=club_whatsapp_admin_router)
api_router.include_router(router=club_whatsapp_hook_router)
# AI assist (app/api/ai): /clubs/ai/... before club_router, /events/{id}/ai/... before the events router.
api_router.include_router(router=ai_club_router)
api_router.include_router(router=ai_event_router)
api_router.include_router(router=payment_gateways_admin_router)
# Before club_router too: /clubs/alerts and /clubs/messages are literal paths.
api_router.include_router(router=club_alerts_router)
# Social auto-posting (app/api/social): /clubs/social/... before club_router,
# /events/{event_id}/share before the events router.
api_router.include_router(router=social_club_router)
api_router.include_router(router=social_public_router)
api_router.include_router(router=social_events_router)
# Outgoing webhooks (app/api/webhooks_out): /clubs/integrations/webhooks/... before club_router.
api_router.include_router(router=webhooks_club_router)
api_router.include_router(router=webhooks_admin_router)
api_router.include_router(router=message_quota_club_router)
api_router.include_router(router=message_quota_admin_router)
api_router.include_router(router=message_credits_public_router)
api_router.include_router(router=store_router, tags=["store"])
# Before club_router: /clubs/store would otherwise be read as /clubs/{club_id}.
api_router.include_router(router=store_club_router, tags=["store"])
api_router.include_router(router=store_public_router, tags=["store"])
# Ticket types, discount codes, waiting lists: before club_router (/clubs/discount-codes)
# and the events router (/events/{event_id}/...).
api_router.include_router(router=ticketing_router)
api_router.include_router(router=ticketing_public_router)
# Registration requests (app/api/approvals): /events/registration/{id}/requests
# before the events router, and /registration-requests/mine before /{token}.
# A guest giving a free ticket back by their email's link, and the club's list of those (app/api/ticket_cancel).
api_router.include_router(router=ticket_cancel_router)
api_router.include_router(router=ticket_cancel_club_router)
# A holder handing their ticket to someone else, once, by email (batch 14, app/api/ticket_transfer).
api_router.include_router(router=ticket_transfer_router)
api_router.include_router(router=ticket_transfer_club_router)
# Events a person saved for later (app/api/saved_events).
api_router.include_router(router=saved_events_router)
# An event's questions and answers (batch 5, app/api/event_faq).
api_router.include_router(router=event_faq_router)
# Email alerts about new events (batch 5, app/api/event_alerts).
api_router.include_router(router=event_alerts_router)
api_router.include_router(router=event_alerts_user_router)
# Unsubscribing from a club's marketing-style emails (batch 18, app/api/club_optouts).
api_router.include_router(router=club_optouts_router)
# Saved-search alerts (batch 23, app X5).
api_router.include_router(router=saved_searches_router)
# Agreements to events' guidelines (app/api/guidelines).
api_router.include_router(router=guidelines_router)
# "Download my data" (app/api/data_exports).
api_router.include_router(router=data_exports_router)
api_router.include_router(router=approvals_router)
api_router.include_router(router=approvals_public_router)
api_router.include_router(router=club_router, tags=["clubs"])
# Before the events router: these sit under /events/{event_id} and the
# events router owns the rest of that space.
# "I'm attending" posters (app/api/guest_posters): /events/{event_id}/designs/poster/...
# before event_designs' /designs/{kind}/..., which does not know the kind;
# and the guest's own /posters/{ticket_id}/....
api_router.include_router(router=guest_posters_organiser_router)
api_router.include_router(router=guest_posters_router)
# Referrals (batch 24): the guest's W12.4 page, the wallet, the club's and admin's routes.
api_router.include_router(router=referrals_router)
api_router.include_router(router=event_designs_router, tags=["event-designs"])
api_router.include_router(router=deliveries_router, tags=["deliveries"])
api_router.include_router(router=certificates_router, tags=["certificates"])
api_router.include_router(router=verify_router, tags=["certificates"])
api_router.include_router(router=emails_router, tags=["emails"])
api_router.include_router(router=checkins_router, tags=["check-ins"])
api_router.include_router(router=missing_answers_router)
api_router.include_router(router=idcards_router, tags=["id-cards"])
api_router.include_router(router=people_router, tags=["people"])
api_router.include_router(router=kiosks_admin_router, tags=["kiosks"])
api_router.include_router(router=kiosk_router, tags=["kiosks"])
api_router.include_router(router=self_router, tags=["kiosks"])
api_router.include_router(router=agenda_router, tags=["agenda"])
api_router.include_router(router=organisers_router, tags=["organisers"])
api_router.include_router(router=event_partners_router, tags=["event partners"])
api_router.include_router(router=merch_router, tags=["merch"])
api_router.include_router(router=merch_gate_router, tags=["merch"])
# Event quests (app/api/quests): the organiser's, the door console's, the guest's.
api_router.include_router(router=quests_router)
api_router.include_router(router=quests_gate_router)
api_router.include_router(router=quests_public_router)
# The event games, Hero Cards and the Scavenger Hunt (app/api/games): players and screens, the organiser's, the admin overview.
api_router.include_router(router=games_router)
api_router.include_router(router=games_organiser_router)
api_router.include_router(router=games_admin_router)
api_router.include_router(router=closeout_router, tags=["closeout"])
api_router.include_router(router=hooks_router, tags=["hooks"])
api_router.include_router(router=contacts_router, tags=["contacts"])
# Results, cancelling with refunds, club refunds, a club login's forgotten password (app/api/club_ops).
api_router.include_router(router=club_ops_router)
api_router.include_router(router=club_password_router)
api_router.include_router(router=duplicate_router, tags=["events"])
api_router.include_router(router=admission_router, tags=["admission"])
api_router.include_router(router=messages_router, tags=["emails"])
api_router.include_router(router=files_router, tags=["emails"])
# Profiles, QR codes and the Network (app/api/profiles): before the events
# router, whose /events/{event_id}/... routes would otherwise be tried first.
from app.api.profiles import notices as _profile_notices, recap as _profile_recap  # noqa: E402,F401 (their jobs)
from app.api.profiles.router import (  # noqa: E402
    admin_router as profiles_admin_router,
    events_router as profiles_events_router,
    me_router as profiles_me_router,
    network_router as profiles_network_router,
    profiles_router,
    recap_router as profiles_recap_router,
)

api_router.include_router(router=profiles_me_router)
from app.api.certificates.mine import router as my_certificates_router  # noqa: E402

api_router.include_router(router=my_certificates_router)
api_router.include_router(router=profiles_router)
api_router.include_router(router=profiles_recap_router)
api_router.include_router(router=profiles_network_router)
api_router.include_router(router=profiles_events_router)
api_router.include_router(router=profiles_admin_router)
api_router.include_router(router=events_router, tags=["events"])
api_router.include_router(router=interests_router, tags=["interests"])
api_router.include_router(router=home_router, tags=["home"])
api_router.include_router(router=notifications_router, tags=["notifications"])
api_router.include_router(router=payments_router, tags=["payments"])
api_router.include_router(router=ticket_templates_router, tags=["ticket-templates"])
api_router.include_router(router=certificate_templates_router, tags=["certificate-templates"])
api_router.include_router(router=badges_router, tags=["badges"])
api_router.include_router(router=audit_router)
api_router.include_router(router=admin_alerts_router)
# The job queue at a glance, and a dead job put back (app/api/health.py).
api_router.include_router(router=admin_jobs_router)
# The admin portal's operator tools: payouts, disputes, refunds, admins, settings, jobs, mail, WhatsApp.
api_router.include_router(router=admin_ops_router)
api_router.include_router(router=admin_console_router)
api_router.include_router(router=admin_console_club_router)
# The team's support desk and sales leads (app/api/support, app/api/leads):
# the desk's router first, so /admin/leads/lost-reasons is never read as a lead's id.
api_router.include_router(router=support_public_router)
api_router.include_router(router=support_admin_router)
api_router.include_router(router=leads_public_router)
api_router.include_router(router=leads_admin_router)
api_router.include_router(router=backups_router)
# Before the clubs router: these are literal paths under /clubs, and the
# clubs router owns the parameterised ones.
api_router.include_router(router=subscriptions_club_router)
api_router.include_router(router=email_library_router, tags=["emails"])
api_router.include_router(router=subscriptions_admin_router)
api_router.include_router(router=subscriptions_public_router)
# An admin changing a club's or an event's slug (app/api/slugs).
api_router.include_router(router=slugs_admin_router)


@api_router.get("/background-task-log/{task_id}", tags=["root"])
async def get_background_task_log(
    task_id: UUID, session: SessionDep, user: AdminAuth
) -> BackgroundTaskLogResponseSchema:
    """
    Retrieve a background task log by ID
    """
    log = await service.get_background_task_log(session, task_id)
    if log is None:
        # Not a 500 from the response model failing on None.
        raise CustomHTTPException(404, message="No background task with this id.")
    return log


@api_router.get("/admin/overview", tags=["admin"])
async def get_admin_overview(
    session: SessionDep,
    user: AdminAuth,
    days: int = Query(30, ge=1, le=365, description="Comparison window"),
    top_by: str = Query(
        "followers", description="followers, registrations or revenue"
    ),
) -> dict:
    """
    Everything the admin Overview screen shows, in one response.

    The screen needs roughly fifteen aggregates. As separate endpoints that is
    fifteen round trips for one page load against a single backend instance;
    here it is one, with every figure computed in the database.
    """
    return await admin_overview.get_overview(session, days=days, top_by=top_by)


@api_router.get("/admin/analytics", tags=["admin"])
async def get_admin_dashboard_analytics(
    session: SessionDep, user: AdminAuth
) -> dict:
    """
    Retrieve system-wide analytics for the admin dashboard.
    """
    from sqlalchemy import select, func, and_, cast, Date
    from app.api.users.models import Users
    from app.api.clubs.models import Clubs
    from app.api.events.models import Events
    from app.api.payments.models import PaymentLogs, PaymentStatus
    from app.api.events.test_events import payment_not_test
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    seven_days_ago = now - timedelta(days=7)
    thirty_days_ago = now - timedelta(days=30)
    sixty_days_ago = now - timedelta(days=60)

    # 1. Total Users Base Growth
    total_users_result = await session.execute(select(func.count(Users.id)))
    total_users = total_users_result.scalar() or 0

    users_last_30_result = await session.execute(select(func.count(Users.id)).where(Users.created_at >= thirty_days_ago))
    users_last_30 = users_last_30_result.scalar() or 0

    users_30_days_ago = total_users - users_last_30

    if users_30_days_ago > 0:
        # e.g., if we had 100 users 30 days ago, and 12 joined in the last 30 days, we grew by 12%
        base_growth_pct = int((users_last_30 / users_30_days_ago) * 100)
    else:
        # If we had 0 users before, we grew by 100% implicitly if ANY users joined
        base_growth_pct = 100 if users_last_30 > 0 else 0
    
    total_users_delta = f"+{base_growth_pct}% from last month" if base_growth_pct >= 0 else f"{base_growth_pct}% from last month"

    # 2. Clubs & Delta
    # `is_deleted` matters here: every list endpoint filters it, so counting
    # deleted rows made this card disagree with the table it links to.
    verified_clubs_result = await session.execute(
        select(func.count(Clubs.id)).where(
            Clubs.is_verified == True, Clubs.is_deleted == False
        )
    )
    verified_clubs = verified_clubs_result.scalar() or 0

    new_clubs_7_result = await session.execute(
        select(func.count(Clubs.id)).where(
            and_(
                Clubs.is_verified == True,
                Clubs.is_deleted == False,
                Clubs.created_at >= seven_days_ago,
            )
        )
    )
    new_clubs_7 = new_clubs_7_result.scalar() or 0
    verified_clubs_delta = f"+{new_clubs_7} new this week"

    # 3. Events & Delta
    events_hosted_result = await session.execute(
        select(func.count(Events.id)).where(Events.is_deleted == False, Events.is_test == False)  # batch 13: tests left out
    )
    events_hosted = events_hosted_result.scalar() or 0

    new_events_30_result = await session.execute(
        select(func.count(Events.id)).where(
            Events.is_deleted == False, Events.is_test == False, Events.created_at >= thirty_days_ago
        )
    )
    new_events_30 = new_events_30_result.scalar() or 0
    events_hosted_delta = f"+{new_events_30} this month"

    # 4. Revenue
    #
    # This reported a literal 0 with a "+0% from last month" caption, so the
    # dashboard has always shown no revenue regardless of takings. Read from
    # the payment log and net of refunds, so it agrees with the payments page
    # rather than being a second, larger number for the same thing.
    async def _captured_between(start=None, end=None) -> float:
        filters = [
            PaymentLogs.status == PaymentStatus.captured,
            PaymentLogs.is_deleted == False,
            payment_not_test(),
        ]
        if start is not None:
            filters.append(PaymentLogs.created_at >= start)
        if end is not None:
            filters.append(PaymentLogs.created_at < end)
        total = await session.scalar(
            select(func.coalesce(func.sum(PaymentLogs.amount), 0)).where(*filters)
        )
        return float(total or 0)

    refunded_total = await session.scalar(
        select(func.coalesce(func.sum(PaymentLogs.amount), 0)).where(
            PaymentLogs.status == PaymentStatus.refunded,
            PaymentLogs.is_deleted == False,
            payment_not_test(),
        )
    )
    platform_revenue = await _captured_between() - float(refunded_total or 0)

    revenue_30 = await _captured_between(start=thirty_days_ago)
    revenue_previous_30 = await _captured_between(
        start=sixty_days_ago, end=thirty_days_ago
    )
    if revenue_previous_30 > 0:
        revenue_change = int(
            ((revenue_30 - revenue_previous_30) / revenue_previous_30) * 100
        )
        platform_revenue_delta = (
            f"{'+' if revenue_change >= 0 else ''}{revenue_change}% from last month"
        )
    elif revenue_30 > 0:
        # No baseline to divide by; "+100%" would be an invention.
        platform_revenue_delta = "first revenue this month"
    else:
        platform_revenue_delta = "no revenue yet"

    # 5. Usage Growth Chart Data (Last 7 Days)
    growth_query = select(
        cast(Users.created_at, Date).label("creation_date"),
        func.count(Users.id)
    ).where(
        Users.created_at >= seven_days_ago
    ).group_by(
        cast(Users.created_at, Date)
    ).order_by(
        cast(Users.created_at, Date)
    )
    growth_results = await session.execute(growth_query)
    growth_rows = growth_results.all()

    # Pre-fill empty days for the chart
    user_growth_data = []
    for i in range(6, -1, -1):
        d = now - timedelta(days=i)
        user_growth_data.append({
            "name": d.strftime("%a"), 
            "date": d.date(),
            "users": 0
        })
    
    # Hydrate real counts
    for row in growth_rows:
        row_date = row[0]
        row_count = row[1]
        for gd in user_growth_data:
            if gd["date"] == row_date:
                gd["users"] = row_count
                break

    # Clean off exact datetime keys before sending to React Recharts
    for gd in user_growth_data:
        del gd["date"]

    return {
        "total_users": total_users,
        "total_users_delta": total_users_delta,
        "verified_clubs": verified_clubs,
        "verified_clubs_delta": verified_clubs_delta,
        "events_hosted": events_hosted,
        "events_hosted_delta": events_hosted_delta,
        "platform_revenue": platform_revenue,
        "platform_revenue_delta": platform_revenue_delta,
        "user_growth_data": user_growth_data,
    }


@api_router.get("/admin/analytics/trends", tags=["admin"])
async def get_admin_trends(
    session: SessionDep,
    user: AdminAuth,
    days: int = Query(30, ge=1, le=365, description="Window length in days"),
) -> dict:
    """
    Daily users, events, registrations and revenue, with the preceding window
    for comparison. The dashboard's other figures are counters; these are the
    ones that say whether anything is moving.
    """
    from app.api import admin_insights

    return await admin_insights.get_trends(session, days=days)


@api_router.get("/admin/moderation-queue", tags=["admin"])
async def get_admin_moderation_queue(
    session: SessionDep,
    user: AdminAuth,
    limit: int = Query(20, ge=1, le=100),
) -> dict:
    """Everything waiting on an admin decision, in one response."""
    from app.api import admin_insights

    return await admin_insights.get_moderation_queue(session, limit=limit)
