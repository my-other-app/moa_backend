from app.api.orgs.models import *
from app.api.users.models import *
from app.api.clubs.models import *
from app.api.events.models import *
from app.api.interests.models import *
from app.api.notifications.models import *
from app.api.payments.models import *
from app.api.payment_gateways import models as _payment_gateway_models  # noqa: F401
from app.api.subscriptions.models import *
from app.api.events.volunteer.models import *
from app.api.models import *
from app.api.ticket_templates.models import *
from app.api.certificate_templates.models import *
from app.api.badges.models import *
from app.api.audit.models import *
from app.api.admin_alerts import models as _admin_alert_models  # noqa: F401
# The club dashboard's bell (app/api/club_alerts).
from app.api.club_alerts import models as _club_alert_models  # noqa: F401
# Monthly message counters, statements and Enterprise clubs' own limits (app/api/message_quota).
from app.api.message_quota import models as _message_quota_models  # noqa: F401
from app.api.deliveries.models import *
from app.api.certificates import models as _certificate_models  # noqa: F401
from app.api.emails.models import *
from app.api.checkins.models import *
from app.api.idcards.models import *
from app.api.kiosk.models import *
from app.api.agenda.models import *
# The speakers directory: profiles, contacts, merges, history, follows, claims, agenda links (app/api/speakers).
from app.api.speakers import models as _speaker_models  # noqa: F401
from app.api.merch.models import *
from app.api.closeout.models import *
from app.api.auth.sessions import UserSessions  # noqa: F401
from app.api.auth.verification import EmailVerificationCodes  # noqa: F401
from app.api.auth.password_reset import PasswordResetCodes  # noqa: F401
from app.api.auth.trusted_devices import AdminTrustedDevices  # noqa: F401
from app.api.admin_ops.password_reset import AdminPasswordResets  # noqa: F401
from app.api.links import models as _links_models  # noqa: F401
from app.api.guest_posters import models as _guest_posters_models  # noqa: F401
# Event quests: tasks, milestones, swag rewards, stations (app/api/quests).
from app.api.quests import models as _quests_models  # noqa: F401
from app.api.finance import models as _finance_models  # noqa: F401
from app.api.security import models as _security_models  # noqa: F401
from app.api.threads import models as _threads_models  # noqa: F401
from app.api.store import models as _store_models  # noqa: F401
# Ticket types, discount codes and waiting lists (app/api/ticketing).
from app.api.ticketing import models as _ticketing_models  # noqa: F401
# Registration requests: "Confirm each registration" (app/api/approvals).
from app.api.approvals import models as _approval_models  # noqa: F401
# Tickets the guests gave back by their emails' link (app/api/ticket_cancel).
from app.api.ticket_cancel import models as _ticket_cancel_models  # noqa: F401
# Tickets handed to someone else by their holders (batch 14, app/api/ticket_transfer).
from app.api.ticket_transfer import models as _ticket_transfer_models  # noqa: F401
# Events a person saved for later (app/api/saved_events).
from app.api.saved_events import models as _saved_events_models  # noqa: F401
# An event's questions and answers (batch 5, app/api/event_faq).
from app.api.event_faq import models as _event_faq_models  # noqa: F401
# Email alerts about new events (batch 5, app/api/event_alerts).
from app.api.event_alerts import models as _event_alerts_models  # noqa: F401
# Unsubscribes from clubs' marketing-style emails (batch 18, app/api/club_optouts).
from app.api.club_optouts import models as _club_optouts_models  # noqa: F401
# The daily follower digest's record (batch 19, app/api/follower_digest).
from app.api.follower_digest import models as _follower_digest_models  # noqa: F401
# Saved-search alerts (batch 23, app/api/saved_searches).
from app.api.saved_searches import models as _saved_searches_models  # noqa: F401
# Referrals and the referral wallet (batch 24, app/api/referrals).
from app.api.referrals import models as _referrals_models  # noqa: F401
# Agreements to events' guidelines (app/api/guidelines).
from app.api.guidelines import models as _guidelines_models  # noqa: F401
# "Download my data" requests (app/api/data_exports).
from app.api.data_exports import models as _data_exports_models  # noqa: F401
# Form versions, and asking people for the answers they are missing (app/api/missing_answers).
from app.api.missing_answers import models as _missing_answer_models  # noqa: F401
from app.api.live import models as _live_models  # noqa: F401
from app.api.competitions import models as _competition_models  # noqa: F401
from app.api.sites import models as _site_models  # noqa: F401
from app.api.club_access import models as _club_access_models  # noqa: F401
from app.api.club_domains import models as _club_domain_models  # noqa: F401
# The slugs clubs and events were once at, still answering (app/api/slugs).
from app.api.slugs import models as _slug_models  # noqa: F401
# A club's own WhatsApp number: the connection, quality, templates, inbox (app/api/club_whatsapp).
from app.api.club_whatsapp import models as _club_whatsapp_models  # noqa: F401
from app.api.club_whatsapp import inbox_models as _club_whatsapp_inbox_models  # noqa: F401
# Its spend, consents and broadcasts (app/api/club_whatsapp/reach_models.py).
from app.api.club_whatsapp import reach_models as _club_whatsapp_reach_models  # noqa: F401
# A club's mailbox: its address, threads, mail and files (app/api/club_mailbox).
from app.api.club_mailbox import models as _club_mailbox_models  # noqa: F401
# The platform's own inbox: admin@, developer@, developers@, info@ (app/api/platform_mail).
from app.api.platform_mail import models as _platform_mail_models  # noqa: F401
# The admin WhatsApp inbox for the platform's own number (app/api/platform_whatsapp).
from app.api.platform_whatsapp import models as _platform_whatsapp_models  # noqa: F401
# Results, cancellations, club refunds, guest notices, club password reset codes (app/api/club_ops).
from app.api.club_ops import models as _club_ops_models  # noqa: F401
# Connected AI assistants: clients, grants, tokens, pending actions, announcement drafts (app/api/mcp).
from app.api.mcp import models as _mcp_models  # noqa: F401
# The Integrations API: allocations, keys, partner apps and their OAuth, external ids,
# idempotency, external payments, certificate jobs, usage, the test-mode sandbox (app/api/partner).
from app.api.partner import models as _partner_models  # noqa: F401
from app.api.organisers import models as _organiser_models  # noqa: F401
# An event's own sponsors and partners (app/api/event_partners).
from app.api.event_partners import models as _event_partner_models  # noqa: F401
# Clubs co-hosting another club's event (app/api/cohosts).
from app.api.cohosts import models as _cohost_models  # noqa: F401
# Social auto-posting: connected accounts, posts, poster sizes, sign-in states (app/api/social).
from app.api.social import models as _social_models  # noqa: F401
# Outgoing webhooks: endpoints, changes to send, deliveries (app/api/webhooks_out).
from app.api.webhooks_out import models as _webhooks_out_models  # noqa: F401
from app.api.discover.geocode import GeocodeCache  # noqa: F401
# Profiles and the Network: links, projects, QR codes, saves, encounters, notices, recaps (app/api/profiles).
from app.api.profiles import models as _profile_models  # noqa: F401
from app.api.discover.stats import DiscoverStats  # noqa: F401
# The triggers that keep clubs.place_lat/place_lng, installed with the events table.
from app.api.discover import places as _club_places  # noqa: F401
from app.api.reports import models as _report_models  # noqa: F401
# The team's support desk and sales leads (app/api/support, app/api/leads).
from app.api.support import models as _support_models  # noqa: F401
from app.api.leads import models as _lead_models  # noqa: F401
from app.api.ai import models as _ai_models  # noqa: F401
# The job queue and its runners' heartbeats (app/core/jobs.py).
from app.core import jobs as _jobs  # noqa: F401
from app.api.ledger import models as _ledger_models  # noqa: F401
# The admin portal's operator tools: settings, invites, payouts, fees, refunds, disputes (app/api/admin_ops).
from app.api.admin_ops import models as _admin_ops_models  # noqa: F401
# A club's balance with the platform and the payout run's work list (batch 7, app/api/club_balance).
from app.api.club_balance import models as _club_balance_models  # noqa: F401
# search_text, the search outbox and the grid cells: their triggers go in after every table.
from app.api.search import outbox as _search_outbox, text as _search_text  # noqa: F401
from app.api.discover import cells as _geo_cells  # noqa: F401
# The event games: Hero Cards and the Scavenger Hunt (app/api/games).
from app.api.games import models as _games_models  # noqa: F401
