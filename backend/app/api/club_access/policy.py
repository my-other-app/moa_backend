"""What each role may do, decided from the request alone: method and path.

Checked in the auth dependency for every request a member's session makes, so
a route needs no change to be covered, and a route added later is covered too:
admins and editors are allowed unless a rule here says otherwise, door staff
are refused any change unless a rule here allows it. The club's own account
(the owner) never reaches this — it has no member id.

Keep `can()` in step with the rules: the dashboard hides what a role cannot
open from it, and the server refusing is what actually holds.
"""
import re

ROLE_INFO = {
    "owner": ("Owner", "The club's own account. Everything, including who can sign in."),
    "admin": ("Admin", "Everything except changing who can sign in."),
    "editor": ("Editor", "Events, attendees, messages, designs and the website. No money (ticket prices included), discount codes or club profile."),
    "door": ("Door", "Check-ins, the gate and hand-overs on the day. Sees events and attendees, their contacts masked; changes nothing else and downloads no lists."),
}

WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _rx(*patterns: str) -> re.Pattern:
    return re.compile("|".join(f"(?:{p})" for p in patterns))


# Every member: their own membership, the invite pages (public anyway), and
# the AI assistants connected to the club -- each member sees and disconnects
# their own; owners and admins see and disconnect all (mcp.service decides).
_SELF = _rx(
    r"^/api/v1/clubs/access/me(?:/|$)",
    r"^/api/v1/clubs/access/invite/",
    r"^/api/v1/clubs/connected-apps(?:/|$)",
)
# The bell (app/api/club_alerts): what MyOtherApp told the club. Everyone
# at the club reads it, and marking a notice read is no change to the club.
_BELL = _rx(r"^/api/v1/clubs/alerts(?:/|$)")
# Asking MyOtherApp for help (app/api/support): anyone at the club, door
# staff too -- the request goes to the platform's desk, not into the club's records.
_HELP = _rx(r"^/api/v1/support(?:/|$)")
# The access list itself: an admin may read it; only the owner changes it.
_ACCESS_LIST = _rx(r"^/api/v1/clubs/access/?$")
# Named teams (E6): owners and admins name them and put people on them;
# everyone at the club reads them.
_TEAMS = _rx(r"^/api/v1/clubs/access/teams(?:/|$)")
_ACCESS = _rx(r"^/api/v1/clubs/access(?:/|$)")
# The club account's own credentials and devices, and the account itself.
_OWNER_ACCOUNT = _rx(
    r"^/api/v1/auth/(?:change-password|2fa|sessions|security|admin)",
    r"^/api/v1/user(?:/|$)",
)
# The plan, and buying message credits: money the club's own account spends.
_OWNER_WRITES = _rx(r"^/api/v1/clubs/subscription", r"^/api/v1/clubs/messages/credits(?:/|$)")
# Where the club's money goes, and the keys to its Razorpay account: changed
# by the owner alone (OWNER_ONLY). Read like the rest of the money: admins
# only, and never with the webhook secret (payment_gateways.router).
_GATEWAY = _rx(r"^/api/v1/clubs/payments/gateway(?:/|$)")
# The club's own domain for its website: DNS records, a paid feature, and the
# address every visitor sees. Admins, read and write; nobody else, not even to look.
_SITE_DOMAIN = _rx(r"^/api/v1/clubs/site/domain(?:/|$)")
# The club's own AI key: its provider account, which it pays for. The owner
# and admins, read and write; nobody else. (AI assist itself falls to the
# defaults: drafting and writing are changes, for editors and admins; the
# status and an event's feedback summary are reads, door staff included.)
_AI_KEY = _rx(r"^/api/v1/clubs/ai/key(?:/|$)")
# The Integrations API's side of the dashboard (app/api/partner, app/api/webhooks_out):
# API keys, connecting and disconnecting partner apps, webhook endpoints, usage.
# Keys and connections hand the club's data to other systems, so the owner and
# admins, read and write; nobody else, not even to look.
_INTEGRATIONS = _rx(r"^/api/v1/clubs/integrations(?:/|$)")
# The club's own WhatsApp number (app/api/club_whatsapp). Its connection --
# the keys to the club's Meta account, routing, retention -- is changed by the
# owner and admins. Everything else there (reading the connection's status,
# the inbox, the templates) reaches the route whatever the role: what decides
# is the WhatsApp permission the owner gives a member (club_members.whatsapp),
# which the routes check (club_whatsapp.access), since a rule here sees only
# the role.
_WHATSAPP_ACCOUNT = _rx(r"^/api/v1/clubs/whatsapp/account(?:/|$)")
_WHATSAPP = _rx(r"^/api/v1/clubs/whatsapp(?:/|$)")
# The club's mailbox (app/api/club_mailbox). Its address and settings (the
# handle, retention, the name it sends as) are changed by the owner and
# admins. Everything else there (the mail itself) reaches the route whatever
# the role: the Mail permission the owner gives a member (club_members.mail)
# decides, which the routes check (club_mailbox.access).
_MAILBOX_SETUP = _rx(r"^/api/v1/clubs/mailbox/(?:address|settings)(?:/|$)")
_MAILBOX = _rx(r"^/api/v1/clubs/mailbox(?:/|$)")
# Social auto-posting (app/api/social): door staff none of it, not even to
# look. Connecting and disconnecting the club's accounts (and picking the
# Page a sign-in found), the approval setting, and approving an editor's
# post: owners and admins. Drafting, scheduling (with approval off) and
# seeing results: editors too. The share kit (/api/v1/social/share-kit...)
# is every team member's, door staff included.
_SOCIAL = _rx(r"^/api/v1/clubs/social(?:/|$)")
_SOCIAL_ADMIN_WRITES = _rx(
    r"^/api/v1/clubs/social/accounts(?:/|$)",
    r"^/api/v1/clubs/social/settings/?$",
    r"^/api/v1/clubs/social/posts/[^/]+/approve$",
)
_SOCIAL_ADMIN_READS = _rx(r"^/api/v1/clubs/social/accounts/pending(?:/|$)")

# Money: figures, statements, the ledger, refunds -- an event's payments and
# its refunds, and cancelling it, which refunds everyone (app/api/club_ops).
_MONEY = _rx(
    r"^/api/v1/clubs/finance",
    r"^/api/v1/events/\d+/finance",
    r"^/api/v1/payments/logs",
    r"^/api/v1/events/\d+/(?:payments|refunds|cancel)(?:/|$)",
)
# The contact book: guests' addresses and numbers kept at close-out. Admins
# and editors (who message guests anyway); door staff see names at the gate,
# not a list to take away (as `allows_contacts` for an AI assistant).
_CONTACTS = _rx(r"^/api/v1/clubs/contacts(?:/|$)")
# A list to take away: a file of many guests, followers or contacts -- every
# export (`/export`, `/export.csv`), a spreadsheet, an archive or mailbox
# (.csv, .xlsx, .zip, .mbox), a bundle or a batch of documents. Door staff see
# names at the gate, one guest at a time; they never download the list. Decided
# by the shape of the path, so an export written later is refused to them
# without anyone remembering to add it here (tests/test_club_access.py walks
# every route the API serves and fails if one slips through).
_TAKEAWAY = _rx(
    r"/export(?:[./]|$)",
    r"\.(?:csv|xlsx|xls|zip|mbox)$",
    r"/(?:bundle|batch)(?:\.[a-z]+)?$",
)
# Discount codes: a code gives tickets away (a 100%-off code is a free ticket
# to anyone who has it), so they are money -- owners and admins, read and write.
# The public price check (`POST /events/{id}/discount-codes/check`) is no
# member's request.
_DISCOUNT_CODES = _rx(
    r"^/api/v1/clubs/discount-codes(?:/|$)",
    r"^/api/v1/events/\d+/ticketing/codes(?:/|$)",
)
# The club's public face and setup.
_CLUB_PROFILE_WRITES = _rx(
    r"^/api/v1/clubs/(?:update|cover|logo|socials|create)(?:/|$)",
    r"^/api/v1/clubs/(?:partners|team)(?:/|$)",
)
# Moving answers kept under an old question onto a current one rewrites what
# every guest answered: owners and admins (app/api/missing_answers). Asking
# guests for missing answers is messaging them: editors too, door staff never.
_ANSWERS_MOVE = _rx(r"^/api/v1/events/\d+/answers/move$")
# Putting the current design on every certificate already issued (contract
# §6): it changes documents people hold, so owners and admins only.
_CERTIFICATES_REDESIGN = _rx(r"^/api/v1/events/\d+/certificates/apply-design$")
# Things that cannot be taken back.
_DESTRUCTIVE = _rx(
    r"^/api/v1/events/delete/\d+$",
    r"^/api/v1/events/\d+/closeout/retention/run$",
)
# An event's own setup that is not money or profile (its agenda, its organisers)
# falls to the defaults: door staff may read it, editors and admins change it.
# The club's store catalogue is the events' setup too (what they offer comes
# from it), so it is the same, said here so no club-wide rule ever takes it:
# editors and admins make, change, photograph and delete items; door staff read.
_CLUB_STORE = _rx(r"^/api/v1/clubs/store(?:/|$)")
# The club's speakers (app/api/speakers): the picker, the list with each
# speaker's contact and notes, its spreadsheet, and copying a profile onto
# upcoming events. As editing the club's events: editors and admins, read
# and write; door staff not at all (contacts are not theirs to see).
_SPEAKERS = _rx(r"^/api/v1/clubs/speakers(?:/|$)")

# Co-hosting (app/api/cohosts, docs/COHOSTS.md): who else hosts an event is
# the club's decision, so inviting, cancelling and removing co-hosts (and
# looking for clubs to invite) at the host, and answering an invitation or
# leaving at the co-host, are for owners and admins. Every role reads the list
# and the invitations. (What a co-host may do on the event itself is the
# member's own role here, then cohosts.policy.)
_COHOSTS = _rx(r"^/api/v1/events/\d+/cohosts(?:/|$)", r"^/api/v1/clubs/cohosts(?:/|$)")
_COHOST_SEARCH = _rx(r"^/api/v1/events/\d+/cohosts/search$")

# The only changes door staff make: letting people in and handing things over.
_DOOR_WRITES = _rx(
    r"^/api/v1/events/\d+/gate/",
    r"^/api/v1/events/registration/\d+/attendance/",
    # A handout item's id is a uuid (merch_items.id), never a number.
    r"^/api/v1/events/\d+/merch/[0-9A-Fa-f-]{1,36}/handout(?:/undo)?$",
    r"^/api/v1/events/\d+/store/orders/[^/]+/handover(?:/undo)?$",
    r"^/api/v1/events/volunteer/(?:checkin|validate)/",
    r"^/api/v1/events/\d+/tickets/\d+/send$",
    # Batch 24: the swag desk's "collected" tick for a referral prize.
    r"^/api/v1/events/\d+/referrals/winners/[0-9A-Fa-f-]{1,36}/collected$",
    r"^/api/v1/notifications/read",
)


def routed_path(request) -> str:
    """The path the router matched: the request's decoded path, whole.

    Access rules must read this, never `request.url.path`: that one is the
    path parsed again as an address, so a "?" or "#" sent encoded inside a
    segment would end it early and the rules would judge a shorter path than
    the route being served."""
    return request.scope.get("path") or request.url.path


def allows(role: str, method: str, path: str) -> bool:
    method = method.upper()
    if _SELF.search(path) or _BELL.search(path) or _HELP.search(path):
        return True
    if _OWNER_ACCOUNT.search(path):
        return False
    if role == "door" and _TAKEAWAY.search(path):
        return False
    if _GATEWAY.search(path):
        return role == "admin" and method == "GET"
    if _WHATSAPP_ACCOUNT.search(path):
        return role == "admin" or method not in WRITES
    if _WHATSAPP.search(path):
        return True
    if _MAILBOX_SETUP.search(path):
        return role == "admin" or method not in WRITES
    if _MAILBOX.search(path):
        return True
    if _SOCIAL.search(path):
        if role == "admin":
            return True
        if role != "editor":
            return False
        if method in WRITES and _SOCIAL_ADMIN_WRITES.search(path):
            return False
        return not _SOCIAL_ADMIN_READS.search(path)
    if _TEAMS.search(path):
        return role == "admin" or method not in WRITES
    if _ACCESS.search(path):
        return role == "admin" and method == "GET" and bool(_ACCESS_LIST.search(path))
    if _COHOSTS.search(path):
        return role == "admin" or (method not in WRITES and not _COHOST_SEARCH.search(path))
    if method in WRITES and _OWNER_WRITES.search(path):
        return False
    if _SITE_DOMAIN.search(path) or _AI_KEY.search(path) or _INTEGRATIONS.search(path):
        return role == "admin"
    if role == "admin":
        return True
    if _ANSWERS_MOVE.search(path) or _CERTIFICATES_REDESIGN.search(path):
        return False
    if _DISCOUNT_CODES.search(path):
        return False
    if _CONTACTS.search(path):
        return role == "editor"
    if _CLUB_STORE.search(path):
        return role == "editor" or (role == "door" and method not in WRITES)
    if _SPEAKERS.search(path):
        return role == "editor"
    if _MONEY.search(path):
        return False
    if role == "editor":
        if method in WRITES and (_CLUB_PROFILE_WRITES.search(path) or _DESTRUCTIVE.search(path)):
            return False
        return True
    if role == "door":
        return method not in WRITES or bool(_DOOR_WRITES.search(path))
    return False


def owner_only(method: str, path: str) -> bool:
    """A change no member makes, whatever their role (refused as OWNER_ONLY)."""
    return method.upper() in WRITES and bool(_GATEWAY.search(path))


def can(role: str) -> dict:
    """What the dashboard should offer this role. Mirrors `allows`."""
    owner = role == "owner"
    admin = owner or role == "admin"
    editor = admin or role == "editor"
    return {
        "manage_access": owner,
        "see_access": admin,
        "money": admin,
        # Cancelling an event refunds its guests: money (app/api/club_ops).
        "cancel_events": admin,
        "contacts": editor,
        # Every download of a list: the guest list, the waiting list, the
        # followers, registration requests, ticket and certificate bundles,
        # a batch of ID cards (`_TAKEAWAY`). Door staff see names at the gate.
        "exports": editor,
        # Discount codes give tickets away: money (`_DISCOUNT_CODES`).
        "discount_codes": admin,
        # What tickets cost and hiding a type: money (`allows_ticket_prices`).
        # Editors still name, describe, cap, schedule and order the types.
        "ticket_prices": admin,
        # An event's retention (keep or delete its guests' data, and when),
        # whether contacts are kept, and who gets the closeout report: the
        # host's owner and admins only, never a co-host (closeout.router).
        "retention_settings": admin,
        "club_profile": admin,
        "edit_events": editor,
        "club_store": editor,
        # The club's speakers: the picker, the list, contacts, the spreadsheet (`_SPEAKERS`).
        "speakers": editor,
        "delete_events": admin,
        "door": True,
        "payment_gateway": owner,
        "site_domain": admin,
        "ai_key": admin,
        # The club's own WhatsApp number's connection. The inbox is a
        # permission of its own (`whatsapp_inbox`, from the member's row).
        "whatsapp_account": admin,
        # The club's mailbox's address and settings. Reading and sending mail
        # is a permission of its own (`mail_inbox`, from the member's row).
        "mailbox_manage": admin,
        # Every connected AI assistant, not only one's own (app/api/mcp).
        "connected_apps": admin,
        # The Integrations API: keys, partner apps, webhooks, usage (`_INTEGRATIONS`).
        "integrations": admin,
        # Approving what an assistant asked for: publishing, sending.
        "approve_actions": editor,
        # Confirming or declining registration requests (app/api/approvals):
        # a change, so not door staff, who may still read the queue.
        "decide_requests": editor,
        # Co-hosting (app/api/cohosts): inviting, cancelling and removing
        # co-hosts on the club's events, answering invitations, leaving.
        "manage_cohosts": admin,
        # Missing answers (app/api/missing_answers): asking guests for them,
        # and moving answers kept under an old question onto a current one.
        "ask_answers": editor,
        "move_answers": admin,
        # Putting the current design on certificates already issued (`_CERTIFICATES_REDESIGN`).
        "redesign_issued_certificates": admin,
        # Social auto-posting (app/api/social): the club's accounts and the
        # approval setting, approving, and drafting and scheduling posts.
        "social_accounts": admin,
        "social_approve": admin,
        "social_posts": editor,
    }


# ─── Connected AI assistants (app/api/mcp) ──────────────────────────────
#
# An assistant acts as the person who connected it, and only as far as that
# person's role goes *now*: each tool stands in for the dashboard request
# that does the same thing, and a role may use the tool exactly when `allows`
# lets it make that request. So the rules above stay the one place roles are
# written down, and a tool can never do what its person could not do in the
# dashboard. An id in a path is any id: no rule depends on which event.
MCP_TOOLS = {
    "list_events": ("GET", "/api/v1/clubs/events/list"),
    "get_event": ("GET", "/api/v1/events/0/summary"),
    "event_stats": ("GET", "/api/v1/events/0/summary"),
    "list_registrations": ("GET", "/api/v1/events/registration/0/list"),
    "finance_summary": ("GET", "/api/v1/clubs/finance"),
    "list_store_items": ("GET", "/api/v1/clubs/store"),
    "list_feedback": ("GET", "/api/v1/events/ratings/0"),
    "list_team": ("GET", "/api/v1/clubs/access"),
    "list_past_speakers": ("GET", "/api/v1/clubs/speakers"),
    "create_event_draft": ("POST", "/api/v1/events/create"),
    "update_event_draft": ("PUT", "/api/v1/events/update/0"),
    "create_store_item": ("POST", "/api/v1/clubs/store"),
    "offer_store_items": ("PUT", "/api/v1/events/0/store/offers"),
    "draft_announcement": ("POST", "/api/v1/clubs/notifications/events/0/send"),
    "request_publish_event": ("PATCH", "/api/v1/events/0/closeout/settings"),
    "request_send_announcement": ("POST", "/api/v1/clubs/notifications/events/0/send"),
    # An event's designs (app/api/mcp/design_tools.py): the board's own
    # requests. The poster's are the same rules under /designs/poster/.
    "list_design_starters": ("GET", "/api/v1/events/0/designs/ticket/layout"),
    "get_design_guide": ("GET", "/api/v1/events/0/designs/ticket/layout"),
    "get_event_design": ("GET", "/api/v1/events/0/designs/ticket/layout"),
    "list_design_revisions": ("GET", "/api/v1/events/0/designs/ticket/layout"),
    "preview_event_design": ("POST", "/api/v1/events/0/designs/ticket/layout/preview"),
    "update_event_design": ("PUT", "/api/v1/events/0/designs/ticket/layout"),
    "apply_design_starter": ("PUT", "/api/v1/events/0/designs/ticket/layout"),
    "revert_event_design": ("PUT", "/api/v1/events/0/designs/ticket/layout"),
    "request_issue_certificates": ("POST", "/api/v1/events/0/certificates/issue"),
    # An event's emails and the club's library (app/api/mcp/email_tools.py).
    "list_event_emails": ("GET", "/api/v1/events/0/emails"),
    "get_event_email": ("GET", "/api/v1/events/0/emails/00000000-0000-0000-0000-000000000000"),
    "preview_event_email": ("POST", "/api/v1/events/0/emails/preview"),
    "update_event_email": ("PUT", "/api/v1/events/0/emails/00000000-0000-0000-0000-000000000000"),
    "send_test_email": ("POST", "/api/v1/events/0/emails/test"),
    "request_resend_review_email": ("POST", "/api/v1/events/0/emails/review/REQUEST_RECEIVED/resend"),
    "list_library_emails": ("GET", "/api/v1/clubs/me/emails"),
    "get_library_email": ("GET", "/api/v1/clubs/me/emails/00000000-0000-0000-0000-000000000000"),
    "preview_library_email": ("POST", "/api/v1/clubs/me/emails/preview"),
    "update_library_email": ("PUT", "/api/v1/clubs/me/emails/00000000-0000-0000-0000-000000000000"),
}

#: Each scope's dashboard request: a scope is offered at consent only to a
#: role that could use it. attendees:read is decided by `allows_contacts`.
MCP_SCOPES = {
    "events:read": ("GET", "/api/v1/clubs/events/list"),
    "events:write": ("POST", "/api/v1/events/create"),
    "finance:read": ("GET", "/api/v1/clubs/finance"),
    "store:read": ("GET", "/api/v1/clubs/store"),
    "store:write": ("POST", "/api/v1/clubs/store"),
    "comms:write": ("POST", "/api/v1/clubs/notifications/events/0/send"),
    "team:read": ("GET", "/api/v1/clubs/access"),
    "designs:read": ("GET", "/api/v1/events/0/designs/ticket/layout"),
    "designs:write": ("PUT", "/api/v1/events/0/designs/ticket/layout"),
    "emails:read": ("GET", "/api/v1/events/0/emails"),
    "emails:write": ("PUT", "/api/v1/events/0/emails/00000000-0000-0000-0000-000000000000"),
}

#: An event's money, as the event's own finance page reads it.
EVENT_MONEY = ("GET", "/api/v1/events/0/finance")
#: Approving a pending action is making the request it stands for.
MCP_ACTIONS = {
    "publish_event": ("PATCH", "/api/v1/events/0/closeout/settings"),
    "send_announcement": ("POST", "/api/v1/clubs/notifications/events/0/send"),
    "issue_certificates": ("POST", "/api/v1/events/0/certificates/issue"),
    "resend_review_email": ("POST", "/api/v1/events/0/emails/review/REQUEST_RECEIVED/resend"),
}


def allows_tool(role: str, tool: str) -> bool:
    """Whether this role may use this MCP tool now. The owner may use every one."""
    if role == "owner":
        return True
    route = MCP_TOOLS.get(tool)
    return route is not None and allows(role, *route)


def allows_contacts(role: str) -> bool:
    """Attendees' email addresses and phone numbers, handed to an assistant
    (and so to whoever runs it). Door staff see names at the gate; they do
    not export a list of contacts to a third party."""
    return role in ("owner", "admin", "editor")


def allows_scope(role: str, scope: str) -> bool:
    if scope == "attendees:read":
        return allows_contacts(role)
    if role == "owner":
        return scope in MCP_SCOPES
    route = MCP_SCOPES.get(scope)
    return route is not None and allows(role, *route)


def allows_event_money(role: str) -> bool:
    return role == "owner" or allows(role, *EVENT_MONEY)


def allows_ticket_prices(role: str) -> bool:
    """Setting what a ticket costs, or hiding a type (a hidden free type is a
    free ticket for whoever has its link): money, as the event's finance.
    The path cannot say (the event form saves every type on each save), so
    app/api/ticketing/prices.py decides from the body, by this rule."""
    return allows_event_money(role)


def allows_action(role: str, kind: str) -> bool:
    """Whether this role may approve a pending action of this kind."""
    if role == "owner":
        return True
    route = MCP_ACTIONS.get(kind)
    return route is not None and allows(role, *route)
