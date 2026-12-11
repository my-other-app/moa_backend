from datetime import datetime, timedelta, timezone
import io
import logging
import re
import secrets
import sqlalchemy as sa
from fastapi import File, UploadFile
from sqlalchemy import case, delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, joinedload

from app.response import CustomHTTPException
from app.api.users.models import (
    ADDRESS_CHECKING_PROVIDERS,
    SigninProviders,
    UserAvatars,
    UserInterests,
    UserProfiles,
    UserTypes,
    Users,
)
from app.api.users.schemas import UserCreate
from app.core.auth.authentication import get_password_hash_async
from app.api.clubs.models import ClubUsersLink, Clubs
from app.api.orgs.models import Organizations
from app.core.validations.schema import validate_relations, validate_unique
from app.db.errors import constraint_of
from app.api.interests.models import Interests
from app.api.events.models import EventInterestsLink, EventRegistrationsLink, Events
from app.api.badges.models import UserBadges
from app.db import lock_keys

logger = logging.getLogger(__name__)


def _username_base(full_name: str | None, is_guest: bool = False) -> str:
    base = re.sub(r"[^a-zA-Z0-9_-]", "", (full_name or "").lower().replace(" ", "_"))[:60] or "user"
    return f"guest_{base}" if is_guest else base


async def generate_username(user: Users, session: AsyncSession, is_guest: bool = False):
    """The name itself when it is free, else the name and a random tail.

    It used to count up -- rahul, rahul_1, rahul_2, ... -- one query per
    Rahul already signed up, and two sign-ups at once could pick the same
    one. Now it is at most one indexed probe; create_user retries with a
    fresh tail if the insert still finds the name taken. Deleted accounts
    count: their usernames are still in the table, and still unique."""
    base = _username_base(user.full_name, is_guest)
    taken = await session.scalar(
        select(exists().where(Users.username == base)).execution_options(include_deleted=True)
    )
    if not taken and not is_guest:
        # A handle someone gave up in the last 30 days is not a newcomer's:
        # old /u/ links must not open their page (app/api/profiles).
        from app.api.profiles.service import handle_held

        taken = await handle_held(session, base)
    user.username = f"{base}_{secrets.token_hex(3)}" if taken else base
    return user.username


def same_email(column, email: str):
    """`column` holds `email`, ignoring case and stray spaces.

    Both sides go through the database's own lower() and btrim(), so the
    comparison cannot disagree with ix_users_email_normalised about what
    matches, and the index serves it.
    """
    return func.lower(func.btrim(column)) == func.lower(func.btrim(email))


def emails_match(a: str | None, b: str | None) -> bool:
    """The Python side of same_email, for two addresses already in hand."""
    return (a or "").strip().lower() == (b or "").strip().lower()


async def get_non_club_user_by_email(session: AsyncSession, email: str):
    """The account a staff-entered address belongs to: the door, the
    organiser's own list, an import, a volunteer invite.

    An app account is preferred, so the ticket shows up in the app; otherwise
    the newest guest. Never call this from a public form: whoever typed the
    address has not shown that it is theirs.
    """
    query = (
        select(Users)
        .where(
            same_email(Users.email, email),
            Users.user_type != UserTypes.club,
            Users.is_deleted == False,
        )
        .order_by(
            case((Users.user_type == UserTypes.app_user, 0), else_=1),
            Users.id.desc(),
        )
        .limit(1)
    )
    return await session.scalar(query)


async def email_has_club_account(session: AsyncSession, email: str) -> bool:
    return bool(
        await session.scalar(
            select(
                exists().where(
                    same_email(Users.email, email),
                    Users.user_type == UserTypes.club,
                    Users.is_deleted == False,
                )
            )
        )
    )


async def new_guest(
    session: AsyncSession, full_name: str, email: str, phone: str | None = None
) -> Users:
    """A fresh guest for one sign-up from the public form.

    Flushed, not committed: it is kept only if the registration it was made
    for is, so a refused sign-up leaves no account behind.
    """
    guest = Users(
        full_name=full_name,
        email=email,
        phone=phone,
        user_type=UserTypes.guest,
        provider="email",
    )
    # A random tail rather than generate_username's counter: every sign-up
    # without a sign-in makes one of these, and counting up from guest_rahul
    # past every earlier Rahul is a query per Rahul.
    base = re.sub(r"[^a-zA-Z0-9_-]", "", full_name.lower().replace(" ", "_"))[:60] or "user"
    while True:
        username = f"guest_{base}_{secrets.token_hex(3)}"
        if not await session.scalar(select(exists().where(Users.username == username))):
            break
    guest.username = username
    session.add(guest)
    await session.flush()
    return guest


async def create_user(
    session: AsyncSession,
    full_name: str,
    email: str,
    phone: str | None = None,
    password: str | None = None,
    provider: str = "email",
    user_type: UserTypes = UserTypes.app_user,
    *,
    passwordless: bool = False,
):
    """`passwordless`: an email account made by a sign-in code (batch 19,
    app/api/auth/login_code.py); it has no password until it sets one."""
    # Guests may share an address or a phone; every other kind may not.
    if user_type != UserTypes.guest:
        # An address taken in another case ("Ravi@x" against "ravi@x") is
        # taken: two such accounts would split one person's tickets and make
        # signing in depend on how the address was typed.
        taken = await session.scalar(
            select(Users.id).where(
                same_email(Users.email, email), Users.user_type == user_type, Users.is_deleted == False  # noqa: E712
            ).limit(1)
        )
        if taken is not None:
            raise CustomHTTPException(status_code=400, message="Invalid Request", errors={"email": "email already exists"})
        await validate_unique(
            session,
            unique_together=[
                {"email": (Users, email), "user_type": (Users, user_type)},
                {"phone": (Users, phone), "user_type": (Users, user_type)},
            ],
        )
    user_obj = Users(
        full_name=full_name,
        email=email,
        phone=phone,
        password=password,
        user_type=user_type,
        provider=provider,
    )
    if getattr(provider, "value", provider) in ADDRESS_CHECKING_PROVIDERS:
        # Google and Apple checked the address before handing it over.
        user_obj.email_verified_at = datetime.now(timezone.utc)
    if user_type != UserTypes.guest and provider == "email" and not (passwordless and not password):
        if not password:
            raise CustomHTTPException(400, "Password is required")
        user_obj.password = await get_password_hash_async(user_obj.password)

    is_guest = user_type == UserTypes.guest
    username = await generate_username(user_obj, session, is_guest=is_guest)
    # The probe and the insert are not one step: two sign-ups can still pick
    # one name, or one address. The insert decides, in a SAVEPOINT, so the
    # loser retries with a fresh tail (a name) or gets the answer the check
    # above gives (an address), never a 500.
    for attempt in range(5):
        user_obj.username = username
        try:
            async with session.begin_nested():
                session.add(user_obj)
                await session.flush()
            break
        except IntegrityError as exc:
            name = constraint_of(exc) or ""
            if "username" in name and attempt < 4:
                username = f"{_username_base(full_name, is_guest)}_{secrets.token_hex(3)}"
                continue
            if "email" in name:
                raise CustomHTTPException(status_code=400, message="Invalid Request", errors={"email": "email already exists"})
            if "phone" in name:
                raise CustomHTTPException(status_code=400, message="Invalid Request", errors={"phone": "phone already exists"})
            raise
    await session.commit()

    query = await session.execute(
        select(Users)
        .where(Users.username == username)
        .options(selectinload(Users.profile))
    )
    return query.scalar()


# --- Folding guests into the app account ----------------------------------
#
# A guest is the account the public form, the door, the organiser's list or a
# volunteer invite makes for someone who is not signed in. Once the owner of
# the address signs in to the app, what those guests hold is theirs.

#: Providers that have shown the account owns its address. A password
#: account's address was typed at sign-up, so folding the guests under it
#: into that account would hand their tickets to whoever typed it -- the
#: hole the public form had, one request further on -- until its owner
#: types back the code sent there (Users.email_verified_at).
VERIFIED_PROVIDERS = (SigninProviders.google, SigninProviders.apple)

#: How long an unfinished payment order counts as a payment under way. Within
#: it, a duplicate registration that is being paid for is not retired: the
#: payment would land on a retired row and the guest would have paid for
#: nothing. Razorpay retries its webhooks for a day.
PAYMENT_UNDER_WAY = timedelta(hours=24)

#: First key of the advisory lock that keeps two merges for one account apart.
_MERGE_LOCK = lock_keys.USER_MERGE

_NOTHING = {"merged": False, "guests_merged": 0}


def merges_into(user) -> bool:
    """Whether guests are ever folded into this account: an app account
    whose provider vouched for its address, or whose owner verified it."""
    if user is None or user.is_deleted or not (user.email or "").strip():
        return False
    # By value: an account made in this request still holds the plain string
    # it was created with, not the enum member a load would give.
    kind = getattr(user.user_type, "value", user.user_type)
    return kind == UserTypes.app_user.value and user.email_verified


def _guests_of(app_user: Users):
    return select(Users).where(
        same_email(Users.email, app_user.email),
        Users.user_type == UserTypes.guest,
        Users.is_deleted == False,
        Users.id != app_user.id,
    )


async def merge_guest_into_user(session: AsyncSession, app_user: Users) -> dict:
    """Fold every guest under this app account's address into it.

    Registrations, registration requests, ratings, payment orders, shop
    orders, volunteer places, badges and notifications move over, and the
    guests are retired. Rows
    kept by registration (check-ins, certificates, deliveries, team places,
    merch) follow their registration. Staff and audit columns -- who checked
    someone in, who created what -- stay as they are.

    Addresses match ignoring case and stray spaces. Only an app account that
    has shown it owns its address takes part (merges_into): its provider
    vouched for it, or its owner typed back the code sent there. For any
    other account this does nothing.

    Safe to call on every request: one indexed query when there is nothing to
    fold, and running it again changes nothing. It never raises. The work
    runs in a SAVEPOINT, so a failure is logged and undone on its own and the
    sign-in or page that called it carries on. The caller commits.
    """
    if not merges_into(app_user):
        return dict(_NOTHING)
    try:
        if await session.scalar(_guests_of(app_user).with_only_columns(Users.id).limit(1)) is None:
            return dict(_NOTHING)
        async with session.begin_nested():
            # Two requests from one app launch can both find the same guests;
            # the second waits here, then finds nothing left to fold.
            await session.execute(select(func.pg_advisory_xact_lock(_MERGE_LOCK, app_user.id)))
            guests = list(await session.scalars(_guests_of(app_user).order_by(Users.id)))
            if not guests:
                return dict(_NOTHING)
            summary = await _fold(session, app_user, guests)
    except Exception:
        logger.exception("Could not merge guests into user %s", app_user.id)
        return {**_NOTHING, "failed": True}
    logger.info("Merged guests into user %s: %s", app_user.id, summary)
    return summary


async def merge_guests_now(session: AsyncSession, user: Users) -> dict:
    """merge_guest_into_user for a request that otherwise only reads: what
    was folded is committed, so the read that follows sees it."""
    summary = await merge_guest_into_user(session, user)
    if summary.get("merged"):
        try:
            await session.commit()
        except Exception:
            logger.exception("Could not keep the guests merged into user %s", user.id)
            await session.rollback()
            await session.refresh(user)
    return summary


async def merge_all_guests(session: AsyncSession) -> dict:
    """The merge for every app account that has guests waiting, including
    guests an older, case-sensitive merge left behind. One account at a
    time, each kept as it finishes."""
    from sqlalchemy.orm import aliased

    guest = aliased(Users)
    accounts = list(
        await session.scalars(
            select(Users)
            .where(
                Users.user_type == UserTypes.app_user,
                or_(Users.provider.in_(VERIFIED_PROVIDERS), Users.email_verified_at.is_not(None)),
                Users.is_deleted == False,
                exists().where(
                    same_email(guest.email, Users.email),
                    guest.user_type == UserTypes.guest,
                    guest.is_deleted == False,
                    guest.id != Users.id,
                ),
            )
            .order_by(Users.id)
        )
    )
    totals: dict = {"app_users_checked": len(accounts), "app_users_merged": 0, "failed": 0}
    for account in accounts:
        summary = await merge_guest_into_user(session, account)
        if summary.get("failed"):
            totals["failed"] += 1
            continue
        if not summary.get("merged"):
            continue
        await session.commit()
        totals["app_users_merged"] += 1
        for key, value in summary.items():
            if isinstance(value, int) and not isinstance(value, bool):
                totals[key] = totals.get(key, 0) + value
    return totals


async def _fold(session: AsyncSession, app_user: Users, guests: list[Users]) -> dict:
    from app.api.approvals import service as approvals
    from app.api.events.models import EventRatingsLink
    from app.api.events.volunteer.models import Volunteer
    from app.api.notifications.models import Notifications
    from app.api.payments.models import PaymentOrders
    from app.api.store.models import EventStoreOrders

    guest_ids = [g.id for g in guests]
    archive = _Archive(session, app_user)

    regs_moved, regs_retired, held = await _fold_registrations(session, app_user, guest_ids, archive)
    ratings_moved, ratings_retired, _ = await _fold_per_event(
        session,
        EventRatingsLink,
        app_user,
        guest_ids,
        archive,
        # The newer opinion stands; on a tie, the one given signed in.
        best_first=lambda r: (-(r.updated_at or r.created_at).timestamp(), r.user_id != app_user.id, str(r.id)),
    )
    summary = {
        "merged": True,
        "registrations_transferred": regs_moved,
        "registrations_retired": regs_retired,
        "ratings_transferred": ratings_moved,
        "ratings_retired": ratings_retired,
        "payments_transferred": await _move(session, PaymentOrders, guest_ids, app_user.id),
        "store_orders_transferred": await _move(session, EventStoreOrders, guest_ids, app_user.id),
        "volunteers_transferred": await _move(session, Volunteer, guest_ids, app_user.id),
        "notifications_transferred": await _move(session, Notifications, guest_ids, app_user.id),
        "badges_transferred": await _fold_badges(session, app_user, guest_ids),
        "requests_transferred": await approvals.move_requests(session, guest_ids, app_user.id),
    }

    # A guest still holding a registration that is being paid for stays live
    # until the payment settles; a later run finishes it.
    retired = [g for g in guests if g.id not in held]
    for g in retired:
        g.soft_delete()
    if retired:
        await session.execute(
            update(UserProfiles)
            .where(UserProfiles.user_id.in_([g.id for g in retired]), UserProfiles.is_deleted == False)
            .values(is_deleted=True, deleted_at=datetime.now(timezone.utc))
            .execution_options(synchronize_session=False)
        )
    await session.flush()
    summary["guests_merged"] = len(retired)
    summary["guests_held"] = len(guests) - len(retired)
    return summary


async def _fold_registrations(session: AsyncSession, app_user: Users, guest_ids: list[int], archive) -> tuple[int, int, set]:
    """Registrations, one per event. Where the account and its guests hold
    several for one event, the strongest stays and the rest are retired:

    1. checked in;  2. paid;  3. being paid for right now;  4. holding an
    issued certificate;  5. not revoked;  6. made first.

    A duplicate that is being paid for is never retired: the whole clash
    waits for a later run (see PAYMENT_UNDER_WAY)."""
    from app.api.payments.models import OrderStatus, PaymentOrders

    rows = await _live_rows(session, EventRegistrationsLink, [app_user.id, *guest_ids])
    clashing = [r for rs in _by_event(rows).values() if len(rs) > 1 for r in rs]
    receipts = {r.payment_receipt: r.id for r in clashing if r.payment_receipt}
    paying = set()
    if receipts:
        open_orders = await session.scalars(
            select(PaymentOrders.receipt).where(
                PaymentOrders.receipt.in_(list(receipts)),
                PaymentOrders.status.in_([OrderStatus.created, OrderStatus.attempted]),
                PaymentOrders.created_at >= datetime.now(timezone.utc) - PAYMENT_UNDER_WAY,
                PaymentOrders.is_deleted == False,
            )
        )
        paying = {receipts[receipt] for receipt in open_orders}

    def strongest_first(r):
        return (
            not r.is_attended,
            not (r.is_paid or (r.paid_amount or 0) > 0),
            r.id not in paying,
            not (r.certificate_issued_at is not None and r.certificate_revoked_at is None),
            r.ticket_revoked_at is not None,
            r.created_at,
            str(r.id),
        )

    return await _fold_per_event(
        session,
        EventRegistrationsLink,
        app_user,
        guest_ids,
        archive,
        best_first=strongest_first,
        rows=rows,
        hold=lambda r: r.id in paying,
    )


async def _fold_per_event(session, model, app_user, guest_ids, archive, *, best_first, rows=None, hold=None) -> tuple[int, int, set]:
    """Moves `model`'s live rows from the guests to the account, keeping one
    per event: the first by `best_first`. The others are retired. A clash
    with a row `hold` picks out among the losers is left alone.

    (event_id, user_id, is_deleted) is unique, so a retired row needs an
    account with no retired row for that event yet: its own account if free,
    else another guest being folded, else the app account, else a retired
    archive guest made for the purpose. Losers are retired and flushed
    before winners move, so no statement sees two live rows for one event.
    Returns (moved, retired, ids of guests whose clash was held)."""
    owners = [app_user.id, *guest_ids]
    if rows is None:
        rows = await _live_rows(session, model, owners)
    groups = _by_event(rows)
    taken = await _retired_slots(session, model, [e for e, rs in groups.items() if len(rs) > 1], owners)

    winners, losers, held = [], [], set()
    for rs in groups.values():
        rs.sort(key=best_first)
        best, rest = rs[0], rs[1:]
        if hold is not None and any(hold(r) for r in rest):
            held.update(r.user_id for r in rs if r.user_id != app_user.id)
            continue
        if best.user_id != app_user.id:
            winners.append(best)
        losers.extend(rest)

    for row in losers:
        candidates = [row.user_id, *(g for g in guest_ids if g != row.user_id)]
        if row.user_id != app_user.id:
            candidates.append(app_user.id)
        holder = next((c for c in candidates if (row.event_id, c) not in taken), None)
        if holder is None:
            holder = await archive.free_for(row.event_id, taken)
        taken.add((row.event_id, holder))
        row.user_id = holder
        row.soft_delete()
    await session.flush()
    # A duplicate folded into the one kept: cancelled (app/api/webhooks_out).
    from app.api.webhooks_out import signals as webhooks

    await webhooks.registrations_cancelled(session, losers)
    for row in winners:
        row.user_id = app_user.id
    await session.flush()
    return len(winners), len(losers), held


class _Archive:
    """Retired guests made only to hold a retired duplicate when every account
    in the merge already holds one for that event. Practically never needed;
    without it the merge would have no legal place to put the row."""

    def __init__(self, session: AsyncSession, app_user: Users):
        self.session = session
        self.app_user = app_user
        self.made: list[int] = []

    async def free_for(self, event_id: int, taken: set) -> int:
        for user_id in self.made:
            if (event_id, user_id) not in taken:
                return user_id
        archived = Users(
            full_name=self.app_user.full_name or "Merged guest",
            username=f"merged_{self.app_user.id}_{secrets.token_hex(4)}",
            email=self.app_user.email,
            user_type=UserTypes.guest,
            is_deleted=True,
            deleted_at=datetime.now(timezone.utc),
        )
        self.session.add(archived)
        await self.session.flush()
        self.made.append(archived.id)
        return archived.id


async def _live_rows(session: AsyncSession, model, owners: list[int]) -> list:
    return list(await session.scalars(select(model).where(model.user_id.in_(owners), model.is_deleted == False)))


def _by_event(rows) -> dict:
    groups: dict = {}
    for row in rows:
        groups.setdefault(row.event_id, []).append(row)
    return groups


async def _retired_slots(session: AsyncSession, model, event_ids: list[int], owners: list[int]) -> set:
    """(event_id, user_id) pairs that already hold a retired row. Read on the
    connection rather than through the session: the session hides retired
    rows from every ORM query (app.db.listeners)."""
    if not event_ids:
        return set()
    table = model.__table__
    connection = await session.connection()
    result = await connection.execute(
        select(table.c.event_id, table.c.user_id).where(
            table.c.event_id.in_(event_ids),
            table.c.user_id.in_(owners),
            table.c.is_deleted.is_(True),
        )
    )
    return {(event_id, user_id) for event_id, user_id in result}


async def _move(session: AsyncSession, model, guest_ids: list[int], app_user_id: int) -> int:
    """Every live row of `model` the guests hold, to the account."""
    query = update(model).where(model.user_id.in_(guest_ids))
    if hasattr(model, "is_deleted"):
        query = query.where(model.is_deleted == False)
    result = await session.execute(
        query.values(user_id=app_user_id).execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


async def _fold_badges(session: AsyncSession, app_user: Users, guest_ids: list[int]) -> int:
    """Badges the account does not have yet. (user_id, badge_id) is unique and
    badges cannot be retired, so a badge it already has stays with the
    retired guest."""
    have = set(await session.scalars(select(UserBadges.badge_id).where(UserBadges.user_id == app_user.id)))
    moved = 0
    for badge in await session.scalars(
        select(UserBadges).where(UserBadges.user_id.in_(guest_ids)).order_by(UserBadges.awarded_at, UserBadges.id)
    ):
        if badge.badge_id in have:
            continue
        badge.user_id = app_user.id
        have.add(badge.badge_id)
        moved += 1
    await session.flush()
    return moved


async def following_clubs(
    session: AsyncSession, user_id: int, limit: int = 10, offset: int = 0
):
    """
    Clubs this user follows, in the shape ClubListResponse expects.

    This used to return bare Clubs rows, but ClubListResponse requires
    `followers_count`, `is_following` and `interests`, which a plain row does
    not carry -- so the endpoint raised a ValidationError and returned 500
    every single time it was called. The clubs service already assembles
    exactly that shape and takes `is_following` as a filter, so this delegates
    to it rather than keeping a second, broken projection of the same data.
    """
    user_exists = await session.scalar(
        select(exists().where(Users.id == user_id, Users.is_deleted == False))
    )
    if not user_exists:
        raise CustomHTTPException(status_code=404, message="User not found")

    # Imported here, not at module scope: clubs.service imports from this
    # module, and a top-level import would close the cycle.
    from app.api.clubs import service as clubs_service

    clubs, _total = await clubs_service.get_all_clubs(
        session,
        user_id=user_id,
        is_following=True,
        limit=limit,
        offset=offset,
    )
    # The caller counts separately via count_following_clubs, which the admin
    # route already uses for its own total.
    return clubs


async def create_user_profile(
    session: AsyncSession,
    user_id: int,
    full_name: str,
    whatsapp: str | None = None,
    org_id: str | None = None,
):
    await validate_relations(
        session,
        {
            "user_id": (Users, user_id),
            "org_id": (Organizations, org_id),
        },
    )

    profile = await session.scalar(
        select(UserProfiles).where(UserProfiles.user_id == user_id)
    )
    if profile:
        raise CustomHTTPException(400, "Profile already exists", error_code="PROFILE_EXISTS")
    await validate_unique(
        session,
        unique_together=[{"whatsapp": (UserProfiles, whatsapp)}],
    )
    # The person setting up their own profile (onboarding): the one row
    # made public by default. Every other path makes it private (_ensure_profile).
    profile = UserProfiles(
        user_id=user_id, org_id=org_id, whatsapp=whatsapp, full_name=full_name, is_private=False,
    )
    # Two of these at once both found no profile; one live profile per
    # account (ux_user_profiles_user_live) now decides, and the second hears
    # what it would have heard a moment later.
    try:
        async with session.begin_nested():
            session.add(profile)
            await session.flush()
    except IntegrityError as exc:
        if "user_profiles_user" in (constraint_of(exc) or ""):
            raise CustomHTTPException(400, "Profile already exists", error_code="PROFILE_EXISTS")
        raise
    await session.commit()
    await session.refresh(profile)
    return profile


async def _ensure_profile(session: AsyncSession, user_id: int, full_name: str | None = None) -> UserProfiles:
    """The account's live profile, made first if it has none: an INSERT ...
    ON CONFLICT DO NOTHING, so two requests making it at once make one.

    Made private (is_private): the person has chosen nothing yet, and an
    account from before profiles had no row (the owner's decision: existing
    users start private). Only onboarding's create_user_profile makes a
    public one."""
    profile = await session.scalar(select(UserProfiles).where(UserProfiles.user_id == user_id))
    if profile is not None:
        return profile
    if not full_name:
        full_name = await session.scalar(select(Users.full_name).where(Users.id == user_id)) or ""
    now = datetime.now(timezone.utc)
    await session.execute(
        pg_insert(UserProfiles)
        .values(user_id=user_id, full_name=full_name, is_deleted=False, created_at=now, updated_at=now, is_private=True)
        .on_conflict_do_nothing(index_elements=["user_id"], index_where=sa.text("NOT is_deleted"))
    )
    return await session.scalar(
        select(UserProfiles).where(UserProfiles.user_id == user_id).execution_options(populate_existing=True)
    )


async def update_user_profile(
    session: AsyncSession,
    user_id: int,
    full_name: str,
    whatsapp: str | None = None,
    org_id: str | None = None,
    year: int | None = None,
):
    await validate_relations(
        session,
        {
            "user_id": (Users, user_id),
            "org_id": (Organizations, org_id),
        },
    )

    profile = await session.scalar(
        select(UserProfiles).where(UserProfiles.user_id == user_id)
    )
    if profile is None or profile.whatsapp != whatsapp:
        await validate_unique(
            session,
            unique_together=[{"whatsapp": (UserProfiles, whatsapp)}],
        )
    if profile is None:
        # Made here if missing (e.g. for email login users), race-free.
        profile = await _ensure_profile(session, user_id, full_name)
    profile.whatsapp = whatsapp
    profile.org_id = org_id
    profile.full_name = full_name
    if year is not None:
        profile.study_year = year or None

    await session.commit()
    await session.refresh(profile)
    return profile


async def list_interests(session: AsyncSession, user_id: int):
    query = (
        select(Interests)
        .join(UserInterests, UserInterests.interest_id == Interests.id)
        .where(UserInterests.user_id == user_id)
        .options(joinedload(Interests.category))
    )
    return await session.scalars(query)


async def select_interests(
    session: AsyncSession, user_id: int, interest_ids: list[int]
):
    """Replace the account's interests with these: one DELETE of those no
    longer picked and one INSERT ... SELECT ... ON CONFLICT, whatever the
    list's length. It was a query per interest, and two saves at once could
    leave duplicates. Ids that are not live interests are left out, as before.

    An interest kept keeps its row, and so when it was picked: the shared
    inbox lists a topic's broadcasts from then (app.core.notifications.inbox).
    A topic that leaves the person's list goes from their devices too."""
    from app.core.notifications import topics
    from app.core.notifications.service import int_array

    watch = await topics.has_topic_devices(session, user_id)
    before = await topics.interest_topics(session, user_id) if watch else []
    await session.execute(
        delete(UserInterests)
        .where(UserInterests.user_id == user_id, UserInterests.interest_id != sa.all_(int_array(interest_ids)))
        .execution_options(include_deleted=True, synchronize_session=False)
    )
    if interest_ids:
        now = datetime.now(timezone.utc)
        live = select(
            sa.literal(user_id, sa.Integer),
            Interests.id,
            sa.literal(now, UserInterests.__table__.c.created_at.type),
            sa.literal(now, UserInterests.__table__.c.updated_at.type),
            sa.false(),
        ).where(Interests.id == sa.any_(int_array(interest_ids)), Interests.is_deleted == False)  # noqa: E712
        stmt = pg_insert(UserInterests).from_select(["user_id", "interest_id", "created_at", "updated_at", "is_deleted"], live)
        # A row deleted with the account comes back as new; a live one is left alone.
        await session.execute(stmt.on_conflict_do_update(
            index_elements=["user_id", "interest_id"],
            set_={"is_deleted": False, "deleted_at": None, "created_at": stmt.excluded.created_at, "updated_at": stmt.excluded.updated_at},
            where=UserInterests.is_deleted == True,  # noqa: E712
        ))
    if watch:
        await topics.forget(session, user_id, set(before) - set(await topics.interest_topics(session, user_id)))
    await session.commit()
    _forget_for_you(user_id)
    return None


def _forget_for_you(user_id: int) -> None:
    """Their For You ranking rests on their interests and clubs: work it out afresh."""
    from app.api.events import recommendations

    recommendations.forget(user_id)


async def select_avatar(session: AsyncSession, user_id: int, avatar_id: int | None):
    """The preset picture the person picked (POST /user/avatar/select), or
    none: the avatar picked, or None when cleared.

    Everything that shows a person prefers their uploaded photo to their
    avatar (reports.avatar, the followers list, People Like You), so picking
    an avatar takes the photo away -- it used to stay, and the pick seemed to
    do nothing. Clearing the avatar leaves a photo be. A profile is made if
    the account has none yet; a removed avatar cannot be picked.
    """
    await validate_relations(session, {"user_id": (Users, user_id)})
    avatar = None
    if avatar_id is not None:
        avatar = await session.scalar(
            select(UserAvatars).where(UserAvatars.id == avatar_id, UserAvatars.is_deleted == False,  # noqa: E712
                                      UserAvatars.is_hidden == False)  # noqa: E712
        )
        if avatar is None:
            raise CustomHTTPException(
                404, "That avatar is no longer available. Pick another.", error_code="AVATAR_NOT_FOUND"
            )

    profile = await _ensure_profile(session, user_id)
    profile.avatar_id = avatar_id
    photo = profile.profile_pic if avatar is not None else None
    if photo:
        profile.profile_pic = None
    await session.commit()
    # Only once saved: a save that failed leaves the photo the row still names.
    if photo:
        photo.delete()
    # The avatar as loaded above. It was read back through the profile's
    # relationship after a refresh, a lazy load an async session cannot do:
    # the change was saved and the answer was a 500.
    return avatar


async def get_user_profile(session: AsyncSession, user_id: int):
    await validate_relations(session, {"user_id": (Users, user_id)})

    query = (
        select(Users)
        .where(Users.id == user_id)
        .options(
            joinedload(Users.profile).options(
                joinedload(UserProfiles.avatar), joinedload(UserProfiles.org)
            ),
            selectinload(Users.interests),
        )
    )

    return await session.scalar(query)


async def admin_update_user(
    session: AsyncSession,
    user_id: int,
    full_name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
):
    """
    Correct an account's details.

    Admins could suspend a user but not fix a typo'd email, which is the most
    common support request there is. Only the fields that were sent are
    applied -- unlike the club and event handlers, an omitted field is left
    alone rather than cleared.

    `username` is deliberately not editable: it is referenced in URLs and
    exports, and renaming it silently breaks links that already exist.
    """
    user = await session.scalar(
        select(Users).where(Users.id == user_id, Users.is_deleted == False)
    )
    if not user:
        raise CustomHTTPException(404, "User not found")

    if email and email != user.email:
        # (email, user_type) is unique, so a clash is a 500 from the database
        # unless it is caught here.
        clash = await session.scalar(
            select(Users).where(
                Users.email == email,
                Users.user_type == user.user_type,
                Users.id != user_id,
                Users.is_deleted == False,
            )
        )
        if clash:
            raise CustomHTTPException(400, "Another account already uses that email")
        user.email = email
        # What was verified was the old address; the new one has to be shown
        # to be theirs before anything booked under it comes in.
        user.email_verified_at = None

    if full_name is not None:
        user.full_name = full_name
    if phone is not None:
        user.phone = phone or None

    await session.commit()
    return user


async def admin_delete_user(session: AsyncSession, user_id: int):
    """
    Soft-delete an account.

    Suspension is the reversible option and should be preferred; this exists
    for the cases where a record genuinely has to go. The token version is
    bumped so existing sessions stop immediately rather than running until
    they expire.
    """
    user = await session.scalar(
        select(Users).where(Users.id == user_id, Users.is_deleted == False)
    )
    if not user:
        raise CustomHTTPException(404, "User not found")

    user.soft_delete()
    user.token_version += 1
    if getattr(user.user_type, "value", user.user_type) == "club":
        # A club's account is the club: without it nobody can sign in to it.
        # The club goes to the Trash with it, where restoring the club brings
        # the account back too (clubs.service.restore_club). Left live, it
        # stayed on every list while nobody could run it, and never showed up
        # in the Trash.
        from app.api.clubs.models import Clubs

        from app.api.subscriptions.club_deleted import end_for_deleted_club

        for club in list(await session.scalars(
            select(Clubs).where(Clubs.user_id == user.id, Clubs.is_deleted == False)  # noqa: E712
        )):
            club.is_deleted = True
            club.deleted_at = user.deleted_at
            # Its Razorpay subscription is cancelled with it; restoring the club does not restore it.
            await end_for_deleted_club(session, club)
            # And its connected social accounts are disconnected (app/api/social).
            from app.api.social import hooks as social

            await social.club_deleted(session, club)
    await session.commit()
    return user


async def set_admin_role(session: AsyncSession, user_id: int, role):
    """
    Grant or change an admin role.

    Only meaningful for an admin account; setting it on anyone else would be
    a no-op the caller would reasonably expect to have worked.
    """
    from app.api.users.models import AdminRoles, UserTypes

    user = await session.scalar(
        select(Users).where(Users.id == user_id, Users.is_deleted == False)
    )
    if not user:
        raise CustomHTTPException(404, "User not found")

    user_type = getattr(user.user_type, "value", user.user_type)
    if user_type != UserTypes.admin.value:
        raise CustomHTTPException(
            400, "Only an admin account can have an admin role"
        )

    user.admin_role = role if isinstance(role, AdminRoles) else AdminRoles(role)
    await session.commit()
    return user


async def set_user_active(
    session: AsyncSession, user_id: int, is_active: bool, reason: str | None = None
):
    """
    Suspend or reinstate an account.

    Distinct from deletion on purpose: the only lever an admin had was
    soft-delete, which removes the account rather than restricting it and has
    no undo in the product. A suspended user keeps everything and can be let
    back in.

    Suspending also bumps `token_version`, which invalidates every token
    already issued -- without it the user would keep working until their
    current session expired, which is not what "suspended" means.
    """
    user = await session.scalar(
        select(Users).where(Users.id == user_id, Users.is_deleted == False)
    )
    if not user:
        raise CustomHTTPException(404, "User not found")

    user.is_active = is_active
    user.suspended_reason = reason if not is_active else None
    if not is_active:
        user.token_version += 1

    await session.commit()
    return user


async def get_user_admin_detail(session: AsyncSession, user_id: int):
    """
    One user with everything an admin needs to judge the account.

    The counts are aggregates rather than lengths of loaded collections: a
    user with two thousand registrations should not be pulled into memory to
    show the number 2000. Each list has its own paginated endpoint.
    """
    user = await session.scalar(
        select(Users)
        .where(Users.id == user_id, Users.is_deleted == False)
        .options(
            joinedload(Users.profile).options(
                joinedload(UserProfiles.avatar), joinedload(UserProfiles.org)
            ),
            selectinload(Users.interests),
        )
    )
    if not user:
        raise CustomHTTPException(404, "User not found")

    registrations = EventRegistrationsLink
    base = [registrations.user_id == user_id, registrations.is_deleted == False]

    async def count_registrations(*extra):
        return await session.scalar(
            select(func.count(registrations.id)).where(*base, *extra)
        )

    clubs_following = await session.scalar(
        select(func.count(ClubUsersLink.id)).where(
            ClubUsersLink.user_id == user_id,
            ClubUsersLink.is_following == True,
        )
    )
    events_registered = await count_registrations()
    events_attended = await count_registrations(registrations.is_attended == True)
    events_won = await count_registrations(registrations.is_won == True)
    total_paid = await session.scalar(
        select(func.coalesce(func.sum(registrations.paid_amount), 0)).where(
            *base, registrations.is_paid == True
        )
    )
    badges_earned = await session.scalar(
        select(func.count(UserBadges.id)).where(UserBadges.user_id == user_id)
    )

    return user, {
        "clubs_following": clubs_following or 0,
        "events_registered": events_registered or 0,
        "events_attended": events_attended or 0,
        "events_won": events_won or 0,
        "badges_earned": badges_earned or 0,
        "total_paid": float(total_paid or 0),
        **await admin_person_stats(session, user_id),
    }


async def admin_person_stats(session: AsyncSession, user_id: int) -> dict:
    """Batch 9, the admin's person page (P1, PARITY 4.1): "2 coming up",
    "73% of past events" (came / past), "3 payments · 1 refunded" and the
    club followed last. Each a count on the user's own rows
    (ix_registrations_user, ix_payment_orders_user_created, ix_club_users_user)."""
    from app.api.admin_ops.models import PaymentRefunds
    from app.api.club_ops.models import SUCCEEDED, ClubRefunds
    from app.api.payments.models import PaymentLogs, PaymentOrders, PaymentStatus

    R = EventRegistrationsLink
    now = datetime.now(timezone.utc)
    ends = Events.event_datetime + func.coalesce(Events.duration, 0) * sa.text("INTERVAL '1 hour'")
    upcoming, past, past_came = (await session.execute(
        select(
            func.count().filter(Events.event_datetime > now),
            func.count().filter(ends <= now),
            func.count().filter(ends <= now, R.is_attended == True),  # noqa: E712
        ).select_from(R).join(Events, Events.id == R.event_id)
        .where(R.user_id == user_id, R.is_deleted == False, Events.is_deleted == False)  # noqa: E712
    )).one()
    refunded = or_(
        PaymentLogs.status == PaymentStatus.refunded,
        exists().where(PaymentRefunds.payment_log_id == PaymentLogs.id, PaymentRefunds.kind != "asking"),
        exists().where(ClubRefunds.payment_log_id == PaymentLogs.id, ClubRefunds.status == SUCCEEDED),
    )
    payments, payments_refunded = (await session.execute(
        select(func.count(), func.count().filter(refunded)).select_from(PaymentLogs)
        .join(PaymentOrders, PaymentOrders.id == PaymentLogs.order_id)
        .where(PaymentOrders.user_id == user_id, PaymentLogs.is_deleted == False,  # noqa: E712
               PaymentLogs.status.in_((PaymentStatus.captured, PaymentStatus.refunded, PaymentStatus.disputed)))
    )).one()
    latest = (await session.execute(
        select(Clubs.id, Clubs.name, func.coalesce(ClubUsersLink.followed_at, ClubUsersLink.created_at))
        .join(Clubs, Clubs.id == ClubUsersLink.club_id)
        .where(ClubUsersLink.user_id == user_id, ClubUsersLink.is_following == True,  # noqa: E712
               ClubUsersLink.is_deleted == False, Clubs.is_deleted == False)  # noqa: E712
        .order_by(func.coalesce(ClubUsersLink.followed_at, ClubUsersLink.created_at).desc(), ClubUsersLink.id.desc()).limit(1)
    )).first()
    return {
        "events_upcoming": int(upcoming or 0),
        "events_past": int(past or 0),
        "events_past_attended": int(past_came or 0),
        "payments_count": int(payments or 0),
        "payments_refunded": int(payments_refunded or 0),
        "latest_follow": {"club_id": latest[0], "name": latest[1], "at": latest[2]} if latest else None,
    }


async def refunded_registrations(session: AsyncSession, registrations) -> set:
    """Batch 9 (P1 rows): which of these registrations' payments were
    refunded in full (their order is refunded). One read by receipt."""
    from app.api.payments.models import OrderStatus, PaymentOrders

    receipts = {r.payment_receipt for r in registrations if getattr(r, "payment_receipt", None)}
    if not receipts:
        return set()
    done = set((await session.scalars(
        select(PaymentOrders.receipt).where(PaymentOrders.receipt.in_(receipts), PaymentOrders.status == OrderStatus.refunded)
    )).all())
    return {r.id for r in registrations if r.payment_receipt in done}


async def count_following_clubs(session: AsyncSession, user_id: int) -> int:
    return (
        await session.scalar(
            select(func.count(ClubUsersLink.id)).where(
                ClubUsersLink.user_id == user_id,
                ClubUsersLink.is_following == True,
            )
        )
    ) or 0


async def count_registered_events(
    session: AsyncSession,
    user_id: int,
    is_attended: bool | None = None,
    is_paid: bool | None = None,
    is_won: bool | None = None,
) -> int:
    """Companion to list_registered_events, so pages report a real total."""
    query = select(func.count(EventRegistrationsLink.id)).where(
        EventRegistrationsLink.user_id == user_id,
        EventRegistrationsLink.is_deleted == False,
    )
    if is_paid is not None:
        query = query.where(EventRegistrationsLink.is_paid == is_paid)
    if is_attended is not None:
        query = query.where(EventRegistrationsLink.is_attended == is_attended)
    if is_won is not None:
        query = query.where(EventRegistrationsLink.is_won == is_won)
    return (await session.scalar(query)) or 0


async def update_profile_picture(
    session: AsyncSession,
    user_id: int,
    profile_picture: UploadFile,
) -> dict:
    """Update user's profile picture."""
    # Made first if missing -- with the account's name, which a profile
    # cannot be saved without (it was made without one, and failed).
    profile = await _ensure_profile(session, user_id)
    previous = profile.profile_pic

    content = io.BytesIO(await profile_picture.read())
    profile.profile_pic = {
        "bytes": content,
        "filename": profile_picture.filename,
    }
    # The column checks the bytes as it saves (storage.fields.prepare_image):
    # a file that is not a picture, or is too large, is refused here.
    await session.commit()
    # The old photo goes only now. It was deleted first, so a refused upload
    # left the row naming a photo no longer in the bucket.
    if previous:
        previous.delete()
    await session.refresh(profile)
    # Its links by size: {"thumbnail", "medium", "large", "original"}.
    return profile.profile_pic


async def create_user_avatar(session: AsyncSession, name: str, file: UploadFile):
    avatar = UserAvatars(name=name)
    avatar.image = {"bytes": io.BytesIO(await file.read()), "filename": file.filename}
    session.add(avatar)
    await session.commit()
    await session.refresh(avatar)
    return avatar


async def update_user_avatar(session: AsyncSession, id: int, name: str | None = None, file: UploadFile | None = None):
    avatar = await session.get(UserAvatars, id)
    if not avatar or getattr(avatar, 'is_deleted', False):
        raise CustomHTTPException(404, "Avatar not found")
        
    if name is not None:
        avatar.name = name
        
    if file is not None:
        if avatar.image:
            avatar.image.delete()
        avatar.image = {"bytes": io.BytesIO(await file.read()), "filename": file.filename}
        
    await session.commit()
    await session.refresh(avatar)
    return avatar


async def delete_user_avatar(session: AsyncSession, id: int):
    avatar = await session.get(UserAvatars, id)
    if not avatar or getattr(avatar, 'is_deleted', False):
        raise CustomHTTPException(404, "Avatar not found")
        
    avatar.soft_delete()
    await session.commit()
    return {"message": "Avatar deleted successfully"}


async def list_avatars(session: AsyncSession, include_hidden: bool = False):
    """The avatars a person may pick: none removed, in the order they were
    added. Without the ORDER BY the list followed the table, and an avatar
    an admin renamed or replaced moved to the end."""
    query = (
        select(UserAvatars)
        .where(UserAvatars.is_deleted == False, *(() if include_hidden else (UserAvatars.is_hidden == False,)))  # noqa: E712
        # The admins' order (Avatars page), then the rest as added.
        .order_by(UserAvatars.position.asc().nullslast(), UserAvatars.id)
    )
    return await session.scalars(query)


#: The address a deleted account is left holding: no mail goes there, and
#: no two are alike.
DELETED_EMAIL_DOMAIN = "deleted.invalid"

ADMIN_MUST_BE_REMOVED_FIRST = "ADMIN_MUST_BE_REMOVED_FIRST"


def has_admin_role(user) -> bool:
    """An admin account, or any account still holding an admin role."""
    kind = getattr(user.user_type, "value", user.user_type)
    return kind == UserTypes.admin.value or getattr(user, "admin_role", None) is not None


def refuse_admin_deletion(user) -> None:
    """Batch 11 (owner, 10 Dec): an admin never deletes their own account.
    Another owner removes them as an admin first (Admins → Remove, which
    makes them an app account), and then the account can go."""
    if user is not None and has_admin_role(user):
        raise CustomHTTPException(
            409,
            message="Admin accounts can't be deleted here. Another owner must remove you as an admin first.",
            error_code=ADMIN_MUST_BE_REMOVED_FIRST,
        )


async def delete_user(session: AsyncSession, user_id: int, *, actor=None, reason: str | None = None,
                      request=None, by: str = "self") -> dict:
    """The account's own deletion (DELETE /user/delete), and the admin's
    erasure on a DPDP request (POST /admin/users/{id}/erase, `by="admin"`).

    Soft-deleted, as before, with its follows, registrations, interests and
    profile -- and what identifies the person is scrubbed: the address, the
    phone, the name, the username, the password and the second factor (the
    DPDP Act's erasure; nothing restores an account its owner deleted). The
    address is free for a new sign-up at once. Every session ends and every
    device stops getting pushes.

    Batch 11 (owner, 10 Dec): its registrations, requests, places in line,
    guest records and the rest are anonymised too (users.erasure), audited
    as `user.anonymised`. An admin account is refused (409).

    An admin's deletion (admin_delete_user) keeps the details: a club's
    account comes back with the club when it is restored from the Trash.
    """
    from app.api.auth.sessions import UserSessions
    from app.api.users import erasure
    from app.api.users.models import UserDeviceTokens

    await validate_relations(session, {"user_id": (Users, user_id)})
    user = await session.scalar(select(Users).where(Users.id == user_id))
    refuse_admin_deletion(user)
    # Its guest records, found by its address before the address is scrubbed.
    guests = await erasure.tied_guest_ids(session, user, user.email)
    # Revoked below, once the deletion is saved: it is not kept either way.
    apple_token = user.apple_refresh_token
    user.apple_refresh_token = None
    user.soft_delete()
    user.email = f"deleted-{user.id}-{secrets.token_hex(4)}@{DELETED_EMAIL_DOMAIN}"
    user.phone = None
    user.full_name = "Deleted user"
    # The handle is held 30 days (app/api/profiles): links to it must not
    # open someone else's page the moment it is free.
    from app.api.profiles.service import release_handle

    release_handle(session, user.id, user.username)
    user.username = f"deleted_{user.id}_{secrets.token_hex(3)}"
    user.password = None
    user.email_verified_at = None
    user.totp_secret = None
    user.totp_enabled = False
    user.totp_recovery_codes = None
    user.token_version = (user.token_version or 0) + 1
    # delete user registrations
    follows = select(ClubUsersLink).where(ClubUsersLink.user_id == user_id)
    for follow in await session.scalars(follows):
        follow.soft_delete()
    registrations = select(EventRegistrationsLink).where(
        EventRegistrationsLink.user_id == user_id
    )
    gone = []
    for registration in await session.scalars(registrations):
        registration.soft_delete()
        gone.append(registration)
    # Each registration still on a list is cancelled with the account (app/api/webhooks_out).
    from app.api.webhooks_out import signals as webhooks

    await webhooks.registrations_cancelled(session, gone)
    await session.execute(
        update(UserInterests)
        .where(UserInterests.user_id == user_id, UserInterests.is_deleted == False)  # noqa: E712
        .values(is_deleted=True, deleted_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    profile = await session.scalar(
        select(UserProfiles).where(UserProfiles.user_id == user_id)
    )
    if profile:
        profile.soft_delete()
        profile.full_name = "Deleted user"
        profile.whatsapp = None
    await session.execute(
        delete(UserDeviceTokens)
        .where(UserDeviceTokens.user_id == user_id)
        .execution_options(include_deleted=True, synchronize_session=False)
    )
    await session.execute(
        update(UserSessions)
        .where(UserSessions.user_id == user_id, UserSessions.revoked == False)  # noqa: E712
        .values(revoked=True)
        .execution_options(synchronize_session=False)
    )
    # Batch 10: places in line and registration requests go with the
    # account, as their tickets do -- a deleted account is never offered a
    # place, mailed a claim link, or confirmed into a ticket later.
    released = await _leave_lines_and_requests(session, user_id)
    summary, files = await erasure.erase(session, user, guests=guests, actor=actor, reason=reason, request=request, by=by)
    await session.commit()
    await erasure.remove_files(files)
    if released:
        from app.api.ticketing import waitlist

        for event_id in sorted(released):
            # The places its offers held go to whoever is next.
            await waitlist.fill_soon(session, event_id)
    # Sign in with Apple's token, as App Review requires (5.1.1(v)). Best
    # effort and after the commit: the account is gone whatever Apple says,
    # and a failure is logged (app.api.auth.apple_tokens).
    if apple_token:
        from app.api.auth import apple_tokens

        await apple_tokens.revoke(apple_token)
    return summary


async def _leave_lines_and_requests(session: AsyncSession, user_id: int) -> set:
    """The account's open waiting-list entries are left (an offer's claim
    link dies with it) and its open registration requests withdrawn, as the
    guest's own "leave" and "withdraw" do. The events whose offered places
    were freed, for the line to move. In the caller's transaction."""
    from app.api.approvals.models import APPROVED, PENDING, WITHDRAWN, RegistrationRequests
    from app.api.ticketing.models import LEFT, OFFERED, OPEN_STATUSES, WaitlistEntries

    now = datetime.now(timezone.utc)
    W = WaitlistEntries
    released = set((await session.scalars(
        select(W.event_id).where(W.user_id == user_id, W.status == OFFERED).with_for_update()
    )).all())
    await session.execute(
        update(W).where(W.user_id == user_id, W.status.in_(OPEN_STATUSES))
        .values(status=LEFT, closed_at=now, offer_token=None, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        update(RegistrationRequests)
        .where(RegistrationRequests.user_id == user_id, RegistrationRequests.status.in_((PENDING, APPROVED)))
        .values(status=WITHDRAWN, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    return released


async def list_registered_events(
    session: AsyncSession,
    user_id: int,
    is_attended: bool | None = None,
    is_paid: bool | None = None,
    is_won: bool | None = None,
    limit: int = 10,
    offset: int = 0,
):
    query = (
        select(EventRegistrationsLink)
        .where(
            EventRegistrationsLink.user_id == user_id,
            EventRegistrationsLink.is_deleted == False,
        )
        .options(
            joinedload(EventRegistrationsLink.event).options(
                joinedload(Events.club), joinedload(Events.category)
            )
        )
        # Newest registration first. With no order at all, a page was
        # whatever Postgres returned, and paging could repeat or skip rows.
        .order_by(EventRegistrationsLink.created_at.desc(), EventRegistrationsLink.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if is_paid is not None:
        query = query.where(EventRegistrationsLink.is_paid == is_paid)
    if is_attended is not None:
        query = query.where(EventRegistrationsLink.is_attended == is_attended)
    if is_won is not None:
        query = query.where(EventRegistrationsLink.is_won == is_won)
    return (await session.scalars(query)).all()


async def remove_fcm_token(session: AsyncSession, user_id: int, fcm_token: str) -> int:
    """Sign-out: this account stops getting pushes on the device that held
    this token. Removing a token it never had removes nothing."""
    from app.api.users.models import UserDeviceTokens

    result = await session.execute(
        delete(UserDeviceTokens)
        .where(UserDeviceTokens.user_id == user_id, UserDeviceTokens.fcm_token == fcm_token)
        .execution_options(include_deleted=True, synchronize_session=False)
    )
    await session.commit()
    return int(result.rowcount or 0)


#: Devices one account keeps getting pushes on. Past it the least recently
#: registered go: a token the app stopped sending is a phone long gone.
MAX_DEVICES_PER_USER = 10


async def update_fcm_token(
    session: AsyncSession,
    user_id: int,
    fcm_token: str,
    platform: str,
    supports_topics: bool = False,
):
    """Store the device's FCM token for push notifications: one upsert.

    One install, one account: a token signed in to here stops being anyone
    else's, so a phone handed from one person to the next (or signed out
    without reaching DELETE /user/fcm-token) stops getting the first one's
    pushes. Each of a person's devices keeps its own row.

    `supports_topics`: the app on the device subscribes to its person's FCM
    topics (it sent `topics: 1`). Every registration says it afresh, so an
    app from before topics on the same install says no again."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.api.users.models import UserDeviceTokens

    now = datetime.now(timezone.utc)
    stmt = pg_insert(UserDeviceTokens).values(
        user_id=user_id, fcm_token=fcm_token, platform=platform, supports_topics=bool(supports_topics),
        is_deleted=False, created_at=now, updated_at=now,
    )
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[UserDeviceTokens.fcm_token],
            set_={
                "user_id": user_id, "platform": platform, "supports_topics": bool(supports_topics),
                "is_deleted": False, "deleted_at": None, "updated_at": now,
            },
        )
    )
    # Beyond MAX_DEVICES_PER_USER, the ones registered longest ago go.
    keep = (
        select(UserDeviceTokens.id)
        .where(UserDeviceTokens.user_id == user_id)
        .order_by(UserDeviceTokens.updated_at.desc(), UserDeviceTokens.id.desc())
        .limit(MAX_DEVICES_PER_USER)
        .execution_options(include_deleted=True)
    )
    await session.execute(
        delete(UserDeviceTokens)
        .where(UserDeviceTokens.user_id == user_id, UserDeviceTokens.id.not_in(keep))
        .execution_options(include_deleted=True, synchronize_session=False)
    )
    await session.commit()
