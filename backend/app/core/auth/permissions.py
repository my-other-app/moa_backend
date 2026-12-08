"""What each admin role may do.

`user_type` answers "is this an admin"; this answers "which kind". Keeping the
two separate means roles did not need a second auth system bolted on, and an
endpoint opts in by declaring the capability it needs rather than listing
roles -- so adding a role later does not mean auditing every route.
"""

from typing import Annotated

from fastapi import Depends, status

from app.api.users.models import AdminRoles
from app.core.auth.dependencies import AdminAuth
from app.response import CustomHTTPException

# Capabilities, not roles, at the call site.
VIEW = "view"
MODERATE = "moderate"
MANAGE_MONEY = "manage_money"
DESTROY = "destroy"
IMPERSONATE = "impersonate"
# Editing accounts and granting admin roles. Owner-only: anyone who can
# hand out `owner` can grant themselves anything, so this is the capability
# that gates every other one.
MANAGE_ADMINS = "manage_admins"
# The catalogue: interests, categories, avatars, badge definitions, and the
# club and organisation records themselves. Separate from MODERATE because
# approving one club is a decision about one club, while renaming an interest
# changes what every profile in the product displays. Separate from DESTROY so
# the refusal can say "cannot manage content" rather than claiming a create
# was a deletion.
MANAGE_CONTENT = "manage_content"
# Setting another user's password, which is account takeover by another name.
RESET_CREDENTIALS = "reset_credentials"
# Taking or downloading a database snapshot. Its own capability because it is
# the broadest action the API has: one response carries every user's details,
# every payment and every password hash.
EXPORT_DATA = "export_data"
# A push to every device on the platform: it reaches every person who ever
# installed the app, at once. Owner and Content (owner decision, batch 3: the
# push composer is Content's work), with a daily cap and the audit log.
BROADCAST = "broadcast"
# The admin portal's Sales and System groups (leads, team reports; admins,
# activity log, jobs, developers, backups, settings). Every role but Viewer
# (owner decision, 8 Dec): a viewer reads the platform, not its internals.
SEE_INTERNAL = "see_internal"
# Working Razorpay disputes (notes, evidence). Its own capability because it
# is both money and day-to-day support work: Support kept it from MODERATE,
# Finance needs it, and Content (which moderates) must not have it.
HANDLE_DISPUTES = "handle_disputes"

ROLE_CAPABILITIES: dict[AdminRoles, set[str]] = {
    AdminRoles.viewer: {VIEW},
    AdminRoles.support: {VIEW, MODERATE, HANDLE_DISPUTES},
    # Money pages: payments, payouts, refunds, subscriptions, revenue,
    # disputes. Reads everything (VIEW), changes only money.
    AdminRoles.finance: {VIEW, MANAGE_MONEY, HANDLE_DISPUTES, SEE_INTERNAL},
    # Catalogue and moderation: topics, badges, speakers, avatars,
    # announcements, flagged content.
    AdminRoles.content: {VIEW, MODERATE, MANAGE_CONTENT, SEE_INTERNAL, BROADCAST},
    AdminRoles.owner: {
        VIEW,
        MODERATE,
        MANAGE_MONEY,
        DESTROY,
        IMPERSONATE,
        MANAGE_ADMINS,
        MANAGE_CONTENT,
        RESET_CREDENTIALS,
        EXPORT_DATA,
        BROADCAST,
        HANDLE_DISPUTES,
        SEE_INTERNAL,
    },
}

# The API paths behind the portal's Sales and System groups. Checked for every
# admin request (app.core.auth.dependencies.check_user_type), so a route added
# under one of these prefixes is covered without touching it.
# Follow-ups are not here: the support desk's cases use them too.
SALES_PREFIXES = ("/api/v1/admin/leads",)
# Team reports cover both desks: a viewer in either team keeps them.
TEAM_REPORT_PREFIXES = ("/api/v1/admin/teamwork/reports",)
SYSTEM_PREFIXES = (
    "/api/v1/admin/admins", "/api/v1/admin/audit-log", "/api/v1/admin/jobs", "/api/v1/admin/integrations",
    "/api/v1/admin/backups", "/api/v1/admin/settings",
)


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


async def ensure_section_access(session, request, user) -> None:
    """403 INSUFFICIENT_ADMIN_ROLE when an admin without SEE_INTERNAL (a
    Viewer or Support) asks for a Sales or System path. A viewer an owner put in the
    sales team keeps Leads, and one in any team keeps Team reports: the team
    is the owner's explicit choice."""
    if can(user, SEE_INTERNAL) or request is None:
        return
    path = request.url.path
    refused = _under(path, SYSTEM_PREFIXES)
    if not refused and _under(path, SALES_PREFIXES):
        refused = not await in_team(session, user, "sales")
    if not refused and _under(path, TEAM_REPORT_PREFIXES):
        refused = not await teams_of(session, user)
    if refused:
        raise CustomHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            message="Your admin role cannot open Sales or System",
            error_code="INSUFFICIENT_ADMIN_ROLE",
        )


def role_of(user) -> AdminRoles | None:
    """
    The admin's role, or None when they have none.

    No role means no access (owner decision O1, 8 Dec): an admin is let in
    only once an owner gives them a role. It used to default to owner; the
    migration admin_roles_finance_content gave every admin that existed then
    an explicit role, so nobody was locked out by the change.
    """
    value = getattr(user, "admin_role", None)
    if value is None:
        return None
    return value if isinstance(value, AdminRoles) else AdminRoles(value)


def can(user, capability: str) -> bool:
    role = role_of(user)
    return role is not None and capability in ROLE_CAPABILITIES.get(role, set())


def ensure_has_role(user) -> None:
    """403 ADMIN_ROLE_REQUIRED for an admin no owner has given a role yet."""
    if role_of(user) is None:
        raise CustomHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            message="You have no admin role yet. Ask an owner to give you one.",
            error_code="ADMIN_ROLE_REQUIRED",
        )


def ensure_can(user, capability: str) -> None:
    """403 INSUFFICIENT_ADMIN_ROLE unless this admin's role allows `capability`."""
    if not can(user, capability):
        raise CustomHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            message=f"Your admin role cannot {capability.replace('_', ' ')}",
            error_code="INSUFFICIENT_ADMIN_ROLE",
        )


# ─── Teams: which desk queue an admin works (app/api/support/teams.py) ──────
# On top of the roles, never instead of them: the role says what an admin may
# change on the platform, a team which queue they work. A viewer in the
# support team answers cases and still cannot refund a payment -- the refund
# keeps its own MANAGE_MONEY.


async def teams_of(session, user) -> frozenset[str]:
    """The teams this admin is in (`support`, `sales`); none for anyone else."""
    if user is None or getattr(getattr(user, "user_type", None), "value", getattr(user, "user_type", None)) != "admin":
        return frozenset()
    from sqlalchemy import select

    from app.api.support.models import AdminTeamMembers

    rows = await session.scalars(select(AdminTeamMembers.team).where(AdminTeamMembers.user_id == user.id))
    return frozenset(rows.all())


async def in_team(session, user, team: str) -> bool:
    """Whether this admin is a member of `team`. Admin owners are not
    members by their role: `is_desk_owner` is that question."""
    return team in await teams_of(session, user)


#: More owners than this is not a platform this list was written for.
MAX_OWNERS = 50


async def owners(session, *, with_email: bool = False) -> list[dict]:
    """The active admin owners, oldest first: whom Support can ask (batch 4
    A). A handful of rows on the admins' partial index, never the users
    table."""
    from sqlalchemy import select

    from app.api.users.models import Users, UserTypes

    cols = [Users.id, Users.full_name] + ([Users.email] if with_email else [])
    rows = (await session.execute(
        select(*cols).where(Users.user_type == UserTypes.admin, Users.admin_role == AdminRoles.owner,
                            Users.is_active.is_(True), Users.is_deleted.is_(False))
        .order_by(Users.id).limit(MAX_OWNERS)
    )).all()
    return [{"id": r[0], "name": r[1], **({"email": r[2]} if with_email else {})} for r in rows]


def is_desk_owner(user) -> bool:
    """An admin owner runs the desk: teams, topics, rules, reassigning."""
    return can(user, MANAGE_ADMINS)


# Reading a club's records is VIEW; changing them is MANAGE_CONTENT, the
# capability that editing the club record itself takes (PUT /clubs/admin/{id});
# deleting is DESTROY, as deleting a club is.
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def capability_for_method(method: str) -> str:
    """What an admin needs to use a club's own route with this HTTP method."""
    method = (method or "GET").upper()
    if method in _SAFE_METHODS:
        return VIEW
    if method == "DELETE":
        return DESTROY
    return MANAGE_CONTENT


def ensure_admin_can(user, capability: str) -> None:
    """
    For a route a club uses on its own records and an admin may use on any
    club's: the admin must hold `capability`. A club passes untouched -- its
    access is the ownership check the route already makes.

    The club-only auth dependency (ClubAuth) already holds an admin to the
    capability its HTTP method implies (`capability_for_method`); a route
    calls this only to ask for more, as a download of a whole guest list
    asks for EXPORT_DATA.
    """
    from app.api.events.access import is_admin_user

    if user is not None and is_admin_user(user):
        ensure_can(user, capability)


def requires(capability: str):
    """
    Dependency factory: `admin: Annotated[Users, Depends(requires(DESTROY))]`.

    Layered on AdminAuth rather than replacing it, so the existing
    authentication, suspension and token-version checks all still run first.
    """

    async def checker(user: AdminAuth):
        ensure_can(user, capability)
        return user

    return checker


DestroyAuth = Annotated[object, Depends(requires(DESTROY))]
MoneyAuth = Annotated[object, Depends(requires(MANAGE_MONEY))]
ModerateAuth = Annotated[object, Depends(requires(MODERATE))]
ImpersonateAuth = Annotated[object, Depends(requires(IMPERSONATE))]
ManageAdminsAuth = Annotated[object, Depends(requires(MANAGE_ADMINS))]
ContentAuth = Annotated[object, Depends(requires(MANAGE_CONTENT))]
ResetCredentialsAuth = Annotated[object, Depends(requires(RESET_CREDENTIALS))]
ExportDataAuth = Annotated[object, Depends(requires(EXPORT_DATA))]
BroadcastAuth = Annotated[object, Depends(requires(BROADCAST))]
DisputesAuth = Annotated[object, Depends(requires(HANDLE_DISPUTES))]
