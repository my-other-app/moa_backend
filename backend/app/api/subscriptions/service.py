"""Plan catalogue, club subscriptions, and the entitlement resolver.

`resolve_entitlements` is the function the rest of the product asks "may this
club do this". Everything else here exists to keep the rows it reads correct.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.api.clubs.models import Clubs
from app.api.subscriptions.models import (
    FEATURE_KEYS,
    LIMIT_KEYS,
    BillingCycle,
    ClubSubscriptions,
    PlanFeatures,
    PlanLimits,
    PlanVisibility,
    Plans,
    SubscriptionStatus,
    trial_allowances,
)
from app.response import CustomHTTPException

#: The plan a club falls back to with no subscription of its own.
DEFAULT_PLAN_KEY = "free"

#: The free trial every new club starts with: this plan, this many days, no
#: card and no Razorpay (start_free_trial). Once per club, ever. The plan's
#: features, with the trial's own monthly allowances where the plan sets
#: them (plan_limits.trial_*: 2,000 emails, 50 WhatsApp, 50 AI actions on
#: Pro from migration pricing_adjust).
FREE_TRIAL_PLAN_KEY = "pro"
FREE_TRIAL_DAYS = 14
#: The plan an admin's Enterprise trial gives, and its default length.
ENTERPRISE_PLAN_KEY = "enterprise"
ENTERPRISE_TRIAL_DAYS = 30
#: The club hears this long before an Enterprise trial ends.
ENTERPRISE_TRIAL_REMINDER = timedelta(hours=72)

#: Statuses counted as subscribers on the admin screen (MRR, "N clubs on this
#: plan", whether a plan can be deleted). Whether one row actually grants its
#: plan is `is_entitled`, which also asks whether Razorpay confirmed it.
ENTITLED_STATUSES = (
    SubscriptionStatus.trial,
    SubscriptionStatus.active,
    SubscriptionStatus.past_due,
)

#: Statuses with a Razorpay subscription still able to charge: a second
#: checkout on top of one of these would bill the club twice.
LIVE_BILLED_STATUSES = (
    SubscriptionStatus.pending,
    SubscriptionStatus.trial,
    SubscriptionStatus.active,
    SubscriptionStatus.past_due,
    SubscriptionStatus.paused,
)

#: How long an unconfirmed checkout holds before the club falls back to what
#: it had. The Razorpay checkout link is made to expire at the same moment.
CHECKOUT_TTL = timedelta(hours=24)

#: How long a club that had paid keeps its plan after Razorpay stops retrying
#: a failed renewal (`subscription.halted`). Then it moves to Free.
GRACE_DAYS = 7
#: The club and the admin hear this long before a grace runs out.
GRACE_REMINDER = timedelta(hours=48)
#: A club on a trial hears this long before the trial ends (and billing starts).
TRIAL_REMINDER = timedelta(hours=72)
#: A club on a complimentary plan hears this long before it ends; so do the admins.
COMP_REMINDER = timedelta(days=7)

#: How long after the end of the period it paid for a Razorpay-billed
#: `active` subscription still grants its plan with no word from Razorpay.
#: A renewal's `charged` moves the end on; with none (a webhook lost, a
#: subscription Razorpay stopped without telling us), the plan lapses here
#: rather than running for ever.
RENEWAL_GRACE = timedelta(days=3)

#: Statuses in which a Razorpay subscription can still charge the club, once
#: it has been authorised. A complimentary plan is never granted on top of
#: one of these without stopping it first (409 LIVE_SUBSCRIPTION).
LIVE_AT_RAZORPAY = (
    SubscriptionStatus.trial,
    SubscriptionStatus.active,
    SubscriptionStatus.past_due,
    SubscriptionStatus.paused,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _status(value) -> SubscriptionStatus | None:
    if value is None or isinstance(value, SubscriptionStatus):
        return value
    return SubscriptionStatus(value)


def _when(value) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


def _entitled(*, status, billed, authenticated_at, activated_at, trial_started_at,
              cancel_at_period_end, current_period_end, now, grace_ends_at=None,
              comp_ends_at=None, admin_granted=False, trial_ends_at=None) -> bool:
    status = _status(status)
    if comp_ends_at is not None and comp_ends_at <= now:
        # A complimentary plan ends on time, whether or not the sweep that
        # moves the club back has run yet.
        return False
    if status == SubscriptionStatus.active:
        # Razorpay's `active` holds while the period it paid for (and a few
        # days for the renewal to land) lasts. An admin's grant stands on
        # the admin's word, whatever date is on the row.
        return not (billed and not admin_granted and _lapsed(current_period_end, now))
    if status == SubscriptionStatus.trial:
        # A trial begins when Razorpay says the mandate is authorised, not when
        # checkout opened: a club that closes the checkout gets nothing.
        if billed:
            return authenticated_at is not None
        # A trial nothing bills (the free trial, or an admin's) ends on its
        # date, whether or not the sweep has run; one with no date is the
        # admin's word and stands.
        return trial_ends_at is None or trial_ends_at > now
    if status == SubscriptionStatus.past_due:
        # Razorpay retries a failed renewal for days and a paying club keeps
        # its plan meanwhile. A subscription never paid for has nothing to keep.
        # Once Razorpay gives up, the grace it was given ends on time even if
        # the sweep that moves the club to Free has not run yet.
        if grace_ends_at is not None and grace_ends_at <= now:
            return False
        return not billed or activated_at is not None
    if status == SubscriptionStatus.cancelled:
        # Cancelled by the club at period end: what it paid for (or the trial
        # it was given) runs to the end of the period.
        return bool(
            cancel_at_period_end
            and current_period_end is not None
            and current_period_end > now
            and (activated_at is not None or trial_started_at is not None)
        )
    # pending, paused
    return False


def _lapsed(current_period_end, now) -> bool:
    return current_period_end is not None and current_period_end + RENEWAL_GRACE <= now


def lapsed(subscription: ClubSubscriptions, now: datetime | None = None) -> bool:
    """A Razorpay-billed `active` row whose paid period ended more than
    RENEWAL_GRACE ago with no renewal heard of: it grants nothing."""
    return bool(
        _status(subscription.status) == SubscriptionStatus.active
        and subscription.razorpay_subscription_id is not None
        and subscription.granted_by is None
        and _lapsed(subscription.current_period_end, now or _now())
    )


def is_entitled(subscription: ClubSubscriptions, now: datetime | None = None) -> bool:
    """Whether this row grants its plan right now.

    A row with no Razorpay subscription was put there by an admin, whose word
    is enough; one Razorpay bills must have been confirmed by Razorpay.
    """
    return _entitled(
        status=subscription.status,
        billed=subscription.razorpay_subscription_id is not None,
        authenticated_at=subscription.authenticated_at,
        activated_at=subscription.activated_at,
        trial_started_at=subscription.trial_started_at,
        cancel_at_period_end=subscription.cancel_at_period_end,
        current_period_end=subscription.current_period_end,
        now=now or _now(),
        grace_ends_at=subscription.grace_ends_at,
        comp_ends_at=subscription.comp_ends_at if subscription.complimentary else None,
        admin_granted=subscription.granted_by is not None,
        trial_ends_at=subscription.trial_ends_at,
    )


def free_trial_live(subscription: ClubSubscriptions | None, now: datetime | None = None) -> bool:
    """The club's free trial is running: its plan, whatever else the row says."""
    return bool(
        subscription is not None
        and subscription.trial_plan_id is not None
        and subscription.trial_ends_at is not None
        and subscription.trial_ends_at > (now or _now())
    )


def enterprise_trial_live(subscription: ClubSubscriptions | None, now: datetime | None = None) -> bool:
    """An admin's Enterprise trial is running, laid over what the club has."""
    return bool(
        subscription is not None
        and subscription.enterprise_trial_plan_id is not None
        and subscription.enterprise_trial_ends_at is not None
        and subscription.enterprise_trial_ends_at > (now or _now())
    )


def active_trial(subscription: ClubSubscriptions | None, now: datetime | None = None) -> tuple[str, int, datetime] | None:
    """The trial that decides the club's plan right now, if one does:
    ("enterprise_trial" | "free_trial", plan id, when it ends). An
    Enterprise trial is laid over the free trial as over everything else."""
    now = now or _now()
    if enterprise_trial_live(subscription, now):
        return ("enterprise_trial", subscription.enterprise_trial_plan_id, subscription.enterprise_trial_ends_at)
    if free_trial_live(subscription, now):
        return ("free_trial", subscription.trial_plan_id, subscription.trial_ends_at)
    return None


def chosen_plan(subscription: ClubSubscriptions | None, now: datetime | None = None) -> bool:
    """During the free trial, the club has picked a paid plan that starts
    when the trial ends: a Razorpay subscription authorised (or still being
    checked out) and not cancelled."""
    return bool(
        free_trial_live(subscription, now)
        and subscription.razorpay_subscription_id
        and _status(subscription.status) in (SubscriptionStatus.pending, SubscriptionStatus.trial)
        and not subscription.cancel_at_period_end
    )


def comp_live(subscription: ClubSubscriptions | None, now: datetime | None = None) -> bool:
    """A complimentary plan that is still running."""
    return bool(
        subscription is not None
        and subscription.complimentary
        and _status(subscription.status) == SubscriptionStatus.active
        and (subscription.comp_ends_at is None or subscription.comp_ends_at > (now or _now()))
    )


def comp_over(subscription: ClubSubscriptions | None, now: datetime | None = None) -> bool:
    """A complimentary plan whose end has passed, not yet put away."""
    return bool(
        subscription is not None
        and subscription.complimentary
        and subscription.comp_ends_at is not None
        and subscription.comp_ends_at <= (now or _now())
    )


def live_at_razorpay(subscription: ClubSubscriptions | None) -> bool:
    """A Razorpay subscription that can still charge the club."""
    return bool(
        subscription is not None
        and subscription.razorpay_subscription_id
        and _status(subscription.status) in LIVE_AT_RAZORPAY
    )


def paying(subscription: ClubSubscriptions, now: datetime | None = None) -> bool:
    """
    Whether this row counts as revenue: paid for, and still being paid for.

    Active, or past due with Razorpay still retrying or within the grace it
    gave (a club that had paid). Never a complimentary plan, never a trial,
    and never a row worth nothing (`mrr_paise` 0: a free plan granted by hand).
    """
    if subscription.complimentary or (subscription.mrr_paise or 0) <= 0:
        return False
    status = _status(subscription.status)
    if status == SubscriptionStatus.active:
        return not lapsed(subscription, now)
    if status == SubscriptionStatus.past_due:
        now = now or _now()
        return subscription.activated_at is not None and (
            subscription.grace_ends_at is None or subscription.grace_ends_at > now
        )
    return False


def in_grace(subscription: ClubSubscriptions, now: datetime | None = None) -> bool:
    """Past due, Razorpay has stopped retrying, and the grace has not run out."""
    return (
        _status(subscription.status) == SubscriptionStatus.past_due
        and subscription.grace_ends_at is not None
        and subscription.grace_ends_at > (now or _now())
    )


def previous_entitled(subscription: ClubSubscriptions, now: datetime | None = None) -> bool:
    """Whether what the club had before this checkout still grants its plan."""
    prev = subscription.previous_state or {}
    if not prev.get("plan_id"):
        return False
    return _entitled(
        status=prev.get("status"),
        billed=prev.get("razorpay_subscription_id") is not None,
        authenticated_at=_when(prev.get("authenticated_at")),
        activated_at=_when(prev.get("activated_at")),
        trial_started_at=subscription.trial_started_at,
        cancel_at_period_end=prev.get("cancel_at_period_end"),
        current_period_end=_when(prev.get("current_period_end")),
        now=now or _now(),
        trial_ends_at=_when(prev.get("trial_ends_at")),
    )


def restorable(subscription: ClubSubscriptions, now: datetime | None = None) -> bool:
    """What the club had before is an admin's grant that would still stand
    (no Razorpay subscription: that one was stopped when it was replaced)."""
    prev = subscription.previous_state or {}
    return bool(
        prev.get("plan_id") and not prev.get("razorpay_subscription_id") and previous_entitled(subscription, now)
    )


class Entitlements:
    """What one club may do, resolved from its plan.

    `configured` is false when the platform has no free plan to fall back on.
    That is not the same as "this club may do nothing": see `unlimited`.
    """

    __slots__ = ("plan", "subscription", "limits", "features", "configured", "row", "grant", "trial")

    def __init__(self, *, plan, subscription, limits, features, configured):
        self.plan = plan
        #: The subscription that grants `plan`; None when it is the default.
        self.subscription = subscription
        self.limits = limits
        self.features = features
        self.configured = configured
        #: The club's own subscription row whatever its state (a checkout
        #: pending, a cancelled one), or None.
        self.row = None
        #: The trial `plan` comes from (`active_trial`), or None.
        self.trial = None
        #: status / cycle / current_period_end of whatever grants `plan`.
        self.grant = (
            {
                "status": getattr(subscription.status, "value", subscription.status),
                "cycle": getattr(subscription.cycle, "value", subscription.cycle),
                "current_period_end": subscription.current_period_end,
            }
            if subscription is not None
            else {"status": None, "cycle": None, "current_period_end": None}
        )

    def allows(self, feature: str) -> bool:
        return bool(self.features.get(feature, False))

    def limit(self, key: str) -> int | None:
        """The cap, or None for unlimited."""
        return self.limits.get(key)

    def within(self, key: str, current: int) -> bool:
        cap = self.limit(key)
        return cap is None or current < cap


def _unlimited() -> Entitlements:
    """
    The pre-subscription status quo: everything on, nothing capped.

    Used when no free plan exists. Introducing this domain must not lock every
    existing club out of features they have been using for a year -- a product
    that silently stops working is worse than one that is not yet gated. The
    `configured` flag is false so the admin screen can say so out loud.
    """
    return Entitlements(
        plan=None,
        subscription=None,
        limits={key: None for key in LIMIT_KEYS},
        features={key: True for key in FEATURE_KEYS},
        configured=False,
    )


def _from_plan(plan: Plans, subscription: ClubSubscriptions | None) -> Entitlements:
    # A plan with no limits or features row is misconfigured rather than
    # restrictive. Treating a missing row as "all false" would quietly
    # withdraw every feature from everyone on that plan.
    limits = (
        {key: getattr(plan.limits, key) for key in LIMIT_KEYS}
        if plan.limits
        else {key: None for key in LIMIT_KEYS}
    )
    features = (
        {key: bool(getattr(plan.features, key)) for key in FEATURE_KEYS}
        if plan.features
        else {key: False for key in FEATURE_KEYS}
    )
    return Entitlements(
        plan=plan,
        subscription=subscription,
        limits=limits,
        features=features,
        configured=True,
    )


async def resolve_entitlements(session, club_id: int) -> Entitlements:
    """
    What this club may do.

    The club's subscription when `is_entitled` says it grants its plan; while
    a checkout is pending, what the club had before it; otherwise the default
    plan. Nothing is granted on the strength of a checkout alone: a club that
    opens Razorpay and closes it keeps exactly what it had.
    """
    now = _now()
    row = await get_club_subscription(session, club_id)
    resolved = await _resolve(session, row, now)
    resolved.row = row
    return resolved


async def _live_plan(session, plan_id: int) -> Plans | None:
    return (
        await session.execute(
            select(Plans)
            .where(Plans.id == plan_id, Plans.is_deleted == False)
            .options(selectinload(Plans.limits), selectinload(Plans.features))
        )
    ).scalar_one_or_none()


async def _resolve(session, row, now) -> Entitlements:
    if row is not None:
        trial = active_trial(row, now)
        if trial is not None:
            # A trial is laid over the row: an admin's Enterprise trial, or
            # the free trial (with a paid plan picked during it waiting at
            # Razorpay for the trial's end). The row underneath is untouched.
            plan = await _live_plan(session, trial[1])
            if plan is not None:
                resolved = _from_plan(plan, None)
                if trial[0] == "free_trial":
                    # The plan's features, with the trial's own allowances.
                    resolved.limits.update(trial_allowances(plan.limits))
                resolved.grant = {
                    "status": SubscriptionStatus.trial.value,
                    "cycle": getattr(row.cycle, "value", row.cycle),
                    "current_period_end": trial[2],
                }
                resolved.trial = trial
                return resolved
        if is_entitled(row, now):
            if row.plan and not row.plan.is_deleted:
                return _from_plan(row.plan, row)
        elif (
            (row.status == SubscriptionStatus.pending and previous_entitled(row, now))
            or (comp_over(row, now) and restorable(row, now))
        ):
            # Mid-checkout: the plan the club had keeps going until Razorpay
            # confirms the new one. A complimentary plan that has ended: the
            # admin's grant from before it, until the sweep puts it back.
            previous = (
                await session.execute(
                    select(Plans)
                    .where(Plans.id == row.previous_state["plan_id"], Plans.is_deleted == False)
                    .options(selectinload(Plans.limits), selectinload(Plans.features))
                )
            ).scalar_one_or_none()
            if previous is not None:
                resolved = _from_plan(previous, None)
                prev = row.previous_state
                resolved.grant = {
                    "status": prev.get("status"),
                    "cycle": prev.get("cycle"),
                    "current_period_end": _when(prev.get("current_period_end")),
                }
                return resolved

    default = (
        await session.execute(
            select(Plans)
            .where(Plans.key == DEFAULT_PLAN_KEY, Plans.is_deleted == False)
            .options(selectinload(Plans.limits), selectinload(Plans.features))
        )
    ).scalar_one_or_none()

    return _from_plan(default, None) if default else _unlimited()


# ---------------------------------------------------------------------------
# Plan catalogue
# ---------------------------------------------------------------------------


async def list_plans(session, *, include_hidden: bool = False) -> list[tuple[Plans, int]]:
    """Plans with their subscriber counts, cheapest first.

    The count comes from a grouped query rather than a correlated subquery
    per row: there are a handful of plans and the join would fan out against
    the limits and features eager loads.
    """
    query = (
        select(Plans)
        .where(Plans.is_deleted == False)
        .options(selectinload(Plans.limits), selectinload(Plans.features))
        .order_by(Plans.sort_order, Plans.price_monthly_paise)
    )
    if not include_hidden:
        query = query.where(Plans.visibility == PlanVisibility.public)

    plans = (await session.execute(query)).scalars().all()
    if not plans:
        return []

    counts = dict(
        (
            await session.execute(
                select(ClubSubscriptions.plan_id, func.count(ClubSubscriptions.id))
                .where(
                    ClubSubscriptions.plan_id.in_([p.id for p in plans]),
                    ClubSubscriptions.is_deleted == False,
                    ClubSubscriptions.status.in_(ENTITLED_STATUSES),
                )
                .group_by(ClubSubscriptions.plan_id)
            )
        ).all()
    )
    return [(plan, counts.get(plan.id, 0)) for plan in plans]


async def public_plans(session) -> list[Plans]:
    """The plans on the pricing page: public, not deleted, in display order.

    `legacy` is excluded by the visibility filter itself -- an archived plan
    keeps its subscribers but is no longer for sale.
    """
    return list(
        (
            await session.execute(
                select(Plans)
                .where(Plans.is_deleted == False, Plans.visibility == PlanVisibility.public)
                .options(selectinload(Plans.limits), selectinload(Plans.features))
                .order_by(Plans.sort_order, Plans.price_monthly_paise, Plans.id)
            )
        )
        .scalars()
        .all()
    )


async def requested_plan_key(session, raw: str | None) -> str | None:
    """
    The plan a sign-up form asked for, if it names one on the pricing page.

    Anything else -- a typo, a withdrawn plan, a hidden bespoke one -- is
    dropped rather than refused: the choice is a hint for the admin, and an
    application should not fail over it.
    """
    key = (raw or "").strip().lower()
    if not key or len(key) > 40:
        return None
    found = await session.scalar(
        select(Plans.key).where(
            Plans.key == key,
            Plans.is_deleted == False,
            Plans.visibility == PlanVisibility.public,
        )
    )
    return found


def requested_cycle_value(raw: str | None) -> str | None:
    value = (raw or "").strip().lower()
    return value if value in {cycle.value for cycle in BillingCycle} else None


async def purchasable_plan(session, *, plan_id: int | None = None, plan_key: str | None = None) -> Plans:
    """
    The plan a club may check out: on the pricing page, by id or key.

    Hidden, legacy and deleted plans answer exactly like a plan that does not
    exist (404 PLAN_NOT_AVAILABLE): a bespoke plan is assigned by an admin,
    and its existence is nobody else's business.
    """
    query = (
        select(Plans)
        .where(Plans.is_deleted == False, Plans.visibility == PlanVisibility.public)
        .options(selectinload(Plans.limits), selectinload(Plans.features))
    )
    if plan_id is not None:
        query = query.where(Plans.id == plan_id)
    else:
        query = query.where(Plans.key == (plan_key or "").strip().lower())
    plan = (await session.execute(query)).scalar_one_or_none()
    if plan is None:
        raise CustomHTTPException(
            status_code=404,
            message="That plan is not available.",
            error_code="PLAN_NOT_AVAILABLE",
        )
    return plan


async def get_plan(session, plan_id: int) -> Plans:
    plan = (
        await session.execute(
            select(Plans)
            .where(Plans.id == plan_id, Plans.is_deleted == False)
            .options(selectinload(Plans.limits), selectinload(Plans.features))
        )
    ).scalar_one_or_none()
    if not plan:
        raise CustomHTTPException(status_code=404, message="Plan not found")
    return plan


def validate_prices(price_monthly_paise: int, price_yearly_paise: int) -> None:
    """
    A yearly price above twelve months of the monthly one is rejected.

    Yearly billing is a discount for paying up front; charging more for it is
    always a slipped decimal, and it would be charged before anyone noticed.
    """
    if price_yearly_paise > price_monthly_paise * 12:
        raise CustomHTTPException(
            status_code=422,
            message=(
                "The yearly price is more than twelve times the monthly price. "
                "Yearly billing should not cost more than paying monthly."
            ),
        )


async def subscriber_count(session, plan_id: int) -> int:
    return (
        await session.scalar(
            select(func.count(ClubSubscriptions.id)).where(
                ClubSubscriptions.plan_id == plan_id,
                ClubSubscriptions.is_deleted == False,
                ClubSubscriptions.status.in_(ENTITLED_STATUSES),
            )
        )
    ) or 0


async def archive_or_delete_plan(session, plan: Plans) -> str:
    """
    Withdraw a plan from sale.

    A plan with subscribers is archived to `legacy`, never deleted: deleting
    it would orphan their entitlements and drop them to the free plan without
    anyone deciding that. Only a plan nobody is on can actually go.

    Returns "archived" or "deleted" so the caller can say which happened.
    """
    if await subscriber_count(session, plan.id) > 0:
        plan.visibility = PlanVisibility.legacy
        return "archived"

    plan.soft_delete()
    return "deleted"


# ---------------------------------------------------------------------------
# Subscriptions
# ---------------------------------------------------------------------------


def price_for(plan: Plans, cycle: BillingCycle) -> int:
    # BillingCycle(...) also takes "yearly": request models keep enum values.
    return (
        plan.price_yearly_paise
        if BillingCycle(cycle) == BillingCycle.yearly
        else plan.price_monthly_paise
    )


def mrr_from_price(price_paise: int, cycle: BillingCycle) -> int:
    """A cycle's price as monthly revenue, in paise.

    A yearly subscription contributes a twelfth of its price per month, not
    the whole thing -- summing yearly prices into MRR overstates it by an
    order of magnitude, which is the most common way this number is wrong.
    A subscription is counted at the price it pays (`mrr_of`)."""
    if BillingCycle(cycle) == BillingCycle.yearly:
        return int(price_paise or 0) // 12
    return int(price_paise or 0)


def price_of(subscription: ClubSubscriptions) -> int:
    """What the subscription pays a cycle, in paise: the price it signed up
    at, or (a row from before that was kept) the plan's."""
    if subscription.price_paise is not None:
        return int(subscription.price_paise)
    plan = subscription.plan
    return price_for(plan, subscription.cycle) if plan is not None else 0


def mrr_of(subscription: ClubSubscriptions) -> int:
    """The subscription's monthly revenue at the price it pays. An admin
    editing the plan's price changes what new subscribers pay, not this:
    Razorpay keeps charging existing ones the old price."""
    return mrr_from_price(price_of(subscription), subscription.cycle)


async def get_club_subscription(session, club_id: int, *, for_update: bool = False) -> ClubSubscriptions | None:
    """The club's live row. `for_update` locks it until the transaction ends,
    for a change that calls Razorpay in between (a webhook about the same
    subscription waits rather than acting on what it read before)."""
    query = (
        select(ClubSubscriptions)
        .where(
            ClubSubscriptions.club_id == club_id,
            ClubSubscriptions.is_deleted == False,
        )
        .options(
            selectinload(ClubSubscriptions.plan).selectinload(Plans.limits),
            selectinload(ClubSubscriptions.plan).selectinload(Plans.features),
            selectinload(ClubSubscriptions.trial_plan),
            selectinload(ClubSubscriptions.enterprise_trial_plan),
        )
    )
    if for_update:
        query = query.with_for_update(of=ClubSubscriptions).execution_options(populate_existing=True)
    return (await session.execute(query)).scalar_one_or_none()


async def _live_club(session, club_id: int) -> Clubs:
    club = await session.get(Clubs, club_id)
    if not club or club.is_deleted:
        raise CustomHTTPException(status_code=404, message="Club not found")
    return club


def clear_comp(subscription: ClubSubscriptions) -> bool:
    """No longer complimentary. Returns whether it was."""
    was = bool(subscription.complimentary)
    subscription.complimentary = False
    subscription.comp_reason = None
    subscription.comp_ends_at = None
    subscription.granted_by = None
    subscription.comp_reminded_at = None
    return was


async def assign_plan(
    session,
    *,
    club_id: int,
    plan: Plans,
    cycle: BillingCycle,
    status: SubscriptionStatus = SubscriptionStatus.active,
    granted_by: int | None = None,
) -> ClubSubscriptions:
    """
    Put a club on a plan, without charging anything.

    This is the admin's lever -- moving a club to a bespoke plan, or granting
    one. Taking money is `billing.start_subscription`, deliberately separate:
    nothing in this module should be able to charge a card as a side effect of
    an admin changing a dropdown.

    This is the paid path (a deal invoiced by hand): it counts in MRR at the
    plan's price. A plan given for nothing is `grant_complimentary`.
    """
    await _live_club(session, club_id)

    subscription = await get_club_subscription(session, club_id)
    if subscription is None:
        subscription = ClubSubscriptions(club_id=club_id)
        session.add(subscription)

    clear_comp(subscription)
    # The admin decided what the club has: a free trial still running is
    # over (an Enterprise trial, laid over everything, stays until ended).
    subscription.trial_plan_id = None
    if status == SubscriptionStatus.trial:
        # An admin's trial has no end date of its own (the admin ends it).
        subscription.trial_ends_at = None
    subscription.granted_by = granted_by
    subscription.plan_id = plan.id
    subscription.plan = plan
    subscription.cycle = cycle
    subscription.status = status
    subscription.price_paise = price_for(plan, cycle)
    subscription.mrr_paise = mrr_of(subscription) if status != SubscriptionStatus.cancelled else 0
    subscription.last_failure_reason = None
    # The admin's word stands in for Razorpay's: a plan granted by hand is
    # entitled whether or not a Razorpay subscription sits on the row.
    now = _now()
    if status == SubscriptionStatus.trial:
        subscription.authenticated_at = subscription.authenticated_at or now
        subscription.trial_started_at = subscription.trial_started_at or now
    if status in (SubscriptionStatus.active, SubscriptionStatus.past_due):
        subscription.activated_at = subscription.activated_at or now
    subscription.pending_since = None
    subscription.previous_state = None
    # The admin decided what the club has now; a grace that was running for
    # the old arrangement no longer applies.
    clear_grace(subscription)
    await session.flush()
    return subscription


async def grant_complimentary(
    session,
    *,
    club_id: int,
    plan: Plans,
    cycle: BillingCycle,
    reason: str,
    ends_at: datetime | None,
    granted_by: int | None,
    now: datetime | None = None,
) -> ClubSubscriptions:
    """
    Give a club a plan for nothing: active, worth 0 a month, until `ends_at`
    (or with no end). Never charged and never counted as revenue.

    The caller has already made sure no Razorpay subscription can charge the
    club (router.assign_plan: a live one is cancelled first or refused). Its
    id moves off the row, into `previous_state` with the rest of what the club
    had, so a late webhook about it cannot touch the comp, and the sweep can
    put back an admin's earlier grant when this one ends. Granting over a comp
    keeps what was there before the first one.
    """
    now = now or _now()
    await _live_club(session, club_id)

    subscription = await get_club_subscription(session, club_id)
    if subscription is None:
        subscription = ClubSubscriptions(club_id=club_id)
        session.add(subscription)
        previous = None
    elif subscription.complimentary:
        previous = subscription.previous_state
    elif subscription.plan_id is not None:
        previous = _snapshot(subscription)
    else:
        previous = None

    subscription.plan_id = plan.id
    subscription.plan = plan
    subscription.cycle = cycle
    subscription.status = SubscriptionStatus.active
    subscription.mrr_paise = 0
    subscription.price_paise = 0
    subscription.current_period_end = ends_at
    subscription.razorpay_subscription_id = None
    subscription.last_event_at = None
    subscription.last_failure_reason = None
    subscription.pending_since = None
    subscription.authenticated_at = None
    # Never paid for: `activated_at` means Razorpay took money.
    subscription.activated_at = None
    subscription.trial_ends_at = None
    # A comp replaces what the club had, a free trial included.
    subscription.trial_plan_id = None
    subscription.cancel_at_period_end = False
    subscription.cancel_requested_at = None
    clear_grace(subscription)
    subscription.previous_state = previous

    subscription.complimentary = True
    subscription.comp_reason = reason
    subscription.comp_ends_at = ends_at
    subscription.granted_by = granted_by
    subscription.comp_reminded_at = None
    await session.flush()
    return subscription


def end_comp(subscription: ClubSubscriptions, now: datetime | None = None, *, restore: bool = True) -> str:
    """
    A complimentary plan ends (its date passed) or is revoked: back to an
    admin's grant from before it when `restore` and one would still stand,
    otherwise cancelled, so Free. Returns "restored" or "cancelled".
    """
    now = now or _now()
    clear_comp(subscription)
    if restore and restorable(subscription, now):
        revert_checkout(subscription)
        return "restored"
    subscription.previous_state = None
    subscription.pending_since = None
    subscription.cancel_at_period_end = False
    subscription.cancel_requested_at = subscription.cancel_requested_at or now
    subscription.status = SubscriptionStatus.cancelled
    subscription.mrr_paise = 0
    subscription.current_period_end = now
    return "cancelled"


# ---------------------------------------------------------------------------
# Checkout: pending until Razorpay confirms, and back to what was there if not
# ---------------------------------------------------------------------------

#: The fields a checkout replaces and an abandoned one puts back.
_SNAPSHOT = (
    "plan_id", "cycle", "status", "current_period_end", "mrr_paise", "razorpay_subscription_id",
    "authenticated_at", "activated_at", "trial_ends_at", "cancel_at_period_end",
    "cancel_requested_at", "last_failure_reason", "price_paise", "last_event_at",
)


def _snapshot(subscription: ClubSubscriptions) -> dict:
    out = {}
    for field in _SNAPSHOT:
        value = getattr(subscription, field)
        if isinstance(value, datetime):
            value = value.isoformat()
        elif hasattr(value, "value"):
            value = value.value
        out[field] = value
    return out


async def trial_used(session, club_id: int) -> bool:
    """Whether this club has ever had a trial, on any subscription row."""
    return bool(
        await session.scalar(
            select(func.count(ClubSubscriptions.id)).where(
                ClubSubscriptions.club_id == club_id,
                ClubSubscriptions.trial_started_at.isnot(None),
            )
        )
    )


def record_checkout(
    session,
    *,
    club_id: int,
    subscription: ClubSubscriptions | None,
    plan: Plans,
    cycle: BillingCycle,
    razorpay_subscription_id: str,
    trial_days: int,
    replacing_pending: bool,
    now: datetime,
    starts_at: datetime | None = None,
) -> ClubSubscriptions:
    """
    Note a checkout as `pending`. Grants nothing (see `is_entitled`).

    What the club had is kept in `previous_state` so an abandoned checkout can
    put it back. Replacing a checkout that was itself pending keeps the state
    from before the first one, not the pending one.

    `starts_at`: a plan picked during the free trial, whose billing (and
    Razorpay's own trial) starts when the free trial ends. The free trial
    itself (`trial_plan_id`) is left running.
    """
    if subscription is None:
        subscription = ClubSubscriptions(club_id=club_id)
        session.add(subscription)
    elif not replacing_pending:
        subscription.previous_state = _snapshot(subscription)

    subscription.plan_id = plan.id
    subscription.plan = plan
    subscription.cycle = cycle
    subscription.status = SubscriptionStatus.pending
    subscription.razorpay_subscription_id = razorpay_subscription_id
    subscription.mrr_paise = 0
    # The price the club checks out at: what Razorpay will charge it, and
    # what it is counted at once it pays, whatever the plan costs later.
    subscription.price_paise = price_for(plan, cycle)
    # A new Razorpay subscription: its events start their own order.
    subscription.last_event_at = None
    subscription.current_period_end = None
    subscription.pending_since = now
    subscription.authenticated_at = None
    subscription.activated_at = None
    if starts_at is not None:
        subscription.trial_ends_at = starts_at
    else:
        subscription.trial_ends_at = now + timedelta(days=trial_days) if trial_days else None
    subscription.cancel_at_period_end = False
    subscription.cancel_requested_at = None
    subscription.last_failure_reason = None
    clear_grace(subscription)
    # The checkout route settles a comp that ended and refuses one that has
    # not, so nothing complimentary is left to carry over; cleared all the
    # same, so a paid checkout can never inherit a comp's flags.
    clear_comp(subscription)
    return subscription


def revert_checkout(subscription: ClubSubscriptions) -> None:
    """
    Undo a checkout that was never paid for: back to what the club had, or,
    when it had nothing, a cancelled row (which grants nothing, so Free).

    The abandoned Razorpay id stays on a row with nothing before it, so a
    payment that does arrive late still finds the plan it was for.
    """
    prev = subscription.previous_state
    if prev:
        for field in _SNAPSHOT:
            value = prev.get(field)
            if field == "cycle" and value is not None:
                value = BillingCycle(value)
            elif field == "status" and value is not None:
                value = SubscriptionStatus(value)
            elif field.endswith("_at") or field == "current_period_end":
                value = _when(value)
            elif field == "cancel_at_period_end":
                value = bool(value)
            elif field == "mrr_paise":
                value = int(value or 0)
            elif field == "price_paise":
                value = int(value) if value is not None else None
            setattr(subscription, field, value)
    else:
        subscription.status = SubscriptionStatus.cancelled
        subscription.mrr_paise = 0
    subscription.pending_since = None
    subscription.previous_state = None
    if prev:
        # plan_id moved back; the loaded `plan` still names the abandoned one.
        # Sessions here keep objects across commits, so it is expired for the
        # next query to load afresh rather than served stale.
        from sqlalchemy.orm import object_session

        owner = object_session(subscription)
        if owner is not None:
            owner.expire(subscription, ["plan"])


def settle_stale_pending(subscription: ClubSubscriptions | None, now: datetime | None = None) -> bool:
    """A checkout still pending a day after it opened falls back. Returns
    whether it did. The Razorpay link expires at the same time, so the club
    cannot complete it afterwards."""
    if subscription is None or subscription.status != SubscriptionStatus.pending:
        return False
    since = subscription.pending_since
    if since is None or since > (now or _now()) - CHECKOUT_TTL:
        return False
    revert_checkout(subscription)
    return True


def checkout_confirmed(subscription: ClubSubscriptions) -> None:
    """Razorpay confirmed the checkout: what came before is no longer needed."""
    subscription.pending_since = None
    subscription.previous_state = None


# ---------------------------------------------------------------------------
# Usage against the limits
# ---------------------------------------------------------------------------

IST = timezone(timedelta(hours=5, minutes=30))


def month_start(now: datetime | None = None) -> datetime:
    """The first instant of this calendar month in India, as UTC."""
    local = (now or _now()).astimezone(IST)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


async def usage(session, club_id: int, now: datetime | None = None) -> dict:
    """
    What the club has used of the limits that are counted per club. One
    bounded query each. Per-event limits (registrations, ticket types,
    coupons and merchandise per event) and website templates are not
    here: they are not one number for the club, or nothing records them yet.
    """
    from app.api.club_access.models import ClubMembers
    from app.api.events.models import EventRegistrationsLink, Events
    from app.api.notifications.models import Notifications

    since = month_start(now)
    # Deleted events spelled out (the soft-delete filter's `IS false` form
    # cannot use ix_events_club_start; gates.count says more).
    club_events = select(Events.id).where(Events.club_id == club_id, Events.is_deleted == False)

    events = await session.scalar(
        select(func.count(Events.id)).where(
            Events.club_id == club_id, Events.is_deleted == False, Events.created_at >= since
        )
    )
    registrations = await session.scalar(
        select(func.count()).select_from(EventRegistrationsLink).where(
            EventRegistrationsLink.event_id.in_(club_events),
            EventRegistrationsLink.is_deleted == False,
            EventRegistrationsLink.created_at >= since,
        ).execution_options(include_deleted=True)
    )
    seats = await session.scalar(
        select(func.count(ClubMembers.id)).where(
            ClubMembers.club_id == club_id, ClubMembers.status != "removed"
        )
    )
    # One announcement reaches many phones as one row each; a send is one
    # title, body and event within a minute -- the Announcements page's rule.
    announcements = await session.scalar(
        select(
            func.count(
                func.distinct(
                    func.concat_ws(
                        "|",
                        Notifications.title,
                        Notifications.description,
                        Notifications.event_id,
                        func.date_trunc("minute", Notifications.created_at),
                    )
                )
            )
        ).where(
            Notifications.event_id.in_(club_events),
            Notifications.type == "club_announcement",
            Notifications.is_deleted == False,
            Notifications.created_at >= since,
        )
    )
    return {
        "events_per_month": int(events or 0),
        "registrations_per_month": int(registrations or 0),
        "committee_seats": int(seats or 0),
        "announcements_per_month": int(announcements or 0),
    }


async def current_subscriptions(session) -> list[ClubSubscriptions]:
    """Every club's live row, for the revenue figures: clubs that have been
    deleted are left out (their past payments stay in the ledger)."""
    return list(
        (
            await session.execute(
                select(ClubSubscriptions)
                .join(Clubs, Clubs.id == ClubSubscriptions.club_id)
                .where(ClubSubscriptions.is_deleted == False, Clubs.is_deleted == False)  # noqa: E712
                .options(selectinload(ClubSubscriptions.plan))
            )
        )
        .scalars()
        .all()
    )


async def mrr_totals(session, now: datetime | None = None) -> dict:
    """
    Headline numbers for the admin screen.

    MRR is what paying subscriptions bring in a month (`paying`): never a
    complimentary plan, which has its own count, and never a trial.
    """
    now = now or _now()
    rows = await current_subscriptions(session)
    by_status: dict = {}
    for row in rows:
        by_status[_status(row.status)] = by_status.get(_status(row.status), 0) + 1
    payers = [row for row in rows if paying(row, now)]
    mrr = sum(int(row.mrr_paise or 0) for row in payers)
    comps = sum(1 for row in rows if comp_live(row, now))
    active = sum(
        1 for row in rows if _status(row.status) in ENTITLED_STATUSES and not row.complimentary
    )

    ist = timezone(timedelta(hours=5, minutes=30))
    local = now.astimezone(ist)
    month_start = datetime(local.year, local.month, 1, tzinfo=ist)
    past_due = [row for row in rows if _status(row.status) == SubscriptionStatus.past_due and not row.complimentary]
    return {
        "new_this_month": sum(1 for row in payers if row.activated_at is not None and row.activated_at >= month_start),
        "past_due_paise": sum(int(row.mrr_paise or 0) for row in past_due),
        "mrr_paise": mrr,
        # Annual run rate, the number a board asks for. Derived here so the
        # dashboard cannot multiply it by the wrong factor.
        "arr_paise": mrr * 12,
        "active_subscriptions": active,
        "paying": len(payers),
        "complimentary": comps,
        "trialing": int(by_status.get(SubscriptionStatus.trial, 0)),
        "past_due": int(by_status.get(SubscriptionStatus.past_due, 0)),
        "cancelled": int(by_status.get(SubscriptionStatus.cancelled, 0)),
        "pending": int(by_status.get(SubscriptionStatus.pending, 0)),
        "paused": int(by_status.get(SubscriptionStatus.paused, 0)),
        # Past due, Razorpay done retrying, still within its grace: the ones
        # about to drop to Free unless someone acts.
        "in_grace": sum(1 for row in rows if in_grace(row, now)),
        # Free trials (Pro, no card) and admins' Enterprise trials running now.
        "free_trials": sum(1 for row in rows if free_trial_live(row, now)),
        "enterprise_trials": sum(1 for row in rows if enterprise_trial_live(row, now)),
    }


def mark_charged(subscription: ClubSubscriptions, *, period_end: datetime | None) -> None:
    subscription.status = SubscriptionStatus.active
    if period_end is not None:
        subscription.current_period_end = period_end
    subscription.last_failure_reason = None
    subscription.activated_at = subscription.activated_at or _now()
    checkout_confirmed(subscription)


def mark_failed(subscription: ClubSubscriptions, *, reason: str | None) -> None:
    subscription.last_failure_reason = (reason or "")[:255] or None
    # A checkout that never went through stays pending (and grants nothing);
    # past_due is for a subscription that was running.
    if subscription.status != SubscriptionStatus.pending:
        subscription.status = SubscriptionStatus.past_due


def mark_cancelled(subscription: ClubSubscriptions) -> None:
    now = _now()
    subscription.status = SubscriptionStatus.cancelled
    subscription.mrr_paise = 0
    # Cancelled by the club at period end: access runs to the end of what was
    # paid for (is_entitled). Otherwise it ends now.
    if not (
        subscription.cancel_at_period_end
        and subscription.current_period_end is not None
        and subscription.current_period_end > now
    ):
        subscription.current_period_end = now


# ---------------------------------------------------------------------------
# Grace: a paying club keeps its plan for GRACE_DAYS after Razorpay gives up
# ---------------------------------------------------------------------------


def start_grace(subscription: ClubSubscriptions, now: datetime | None = None, *, days: int = GRACE_DAYS) -> bool:
    """
    Razorpay has stopped retrying a renewal: the club keeps its plan for
    `days` more, then the sweep moves it to Free. Returns whether a grace
    began (False: one was already running -- it is lengthened, never cut).

    Only for a subscription that was paid for and is now past due; a checkout
    or trial that never charged has nothing to keep (`is_entitled`).
    """
    now = now or _now()
    if _status(subscription.status) != SubscriptionStatus.past_due or subscription.activated_at is None:
        return False
    ends = now + timedelta(days=days)
    if subscription.halted_at is not None and subscription.grace_ends_at is not None:
        if subscription.grace_ends_at < ends:
            subscription.grace_ends_at = ends
        return False
    subscription.halted_at = now
    subscription.grace_ends_at = ends
    subscription.grace_reminded_at = None
    return True


def clear_grace(subscription: ClubSubscriptions) -> bool:
    """Paid, resumed or reactivated: the grace is over. Returns whether one was running."""
    running = subscription.halted_at is not None or subscription.grace_ends_at is not None
    subscription.halted_at = None
    subscription.grace_ends_at = None
    subscription.grace_reminded_at = None
    return running


def extend_grace(subscription: ClubSubscriptions, days: int, now: datetime | None = None) -> None:
    """An admin gives a past-due club `days` more: from the grace's end, or
    from now when it has already run out. A past-due club with no grace yet
    (Razorpay still retrying) gets one starting now."""
    now = now or _now()
    if subscription.grace_ends_at is None:
        subscription.halted_at = subscription.halted_at or now
        subscription.grace_ends_at = now + timedelta(days=days)
        subscription.grace_reminded_at = None
        return
    base = max(subscription.grace_ends_at, now)
    subscription.grace_ends_at = base + timedelta(days=days)
    if subscription.grace_ends_at - now > GRACE_REMINDER:
        # A new end far enough off deserves its own "two days left".
        subscription.grace_reminded_at = None


def end_now(subscription: ClubSubscriptions, now: datetime | None = None) -> str:
    """
    Take the plan away now: back to an admin's grant from before the checkout
    when `previous_state` holds one that would still stand, otherwise
    cancelled (so Free). Returns "restored" or "cancelled".
    """
    now = now or _now()
    prev = subscription.previous_state or {}
    if prev.get("plan_id") and not prev.get("razorpay_subscription_id") and previous_entitled(subscription, now):
        revert_checkout(subscription)
        return "restored"
    subscription.cancel_at_period_end = False
    subscription.cancel_requested_at = subscription.cancel_requested_at or now
    subscription.pending_since = None
    subscription.previous_state = None
    mark_cancelled(subscription)
    return "cancelled"


# ---------------------------------------------------------------------------
# The free trial, and an admin's Enterprise trial
# ---------------------------------------------------------------------------


async def plan_by_key(session, key: str) -> Plans | None:
    return (
        await session.execute(
            select(Plans)
            .where(Plans.key == key, Plans.is_deleted == False)
            .options(selectinload(Plans.limits), selectinload(Plans.features))
        )
    ).scalar_one_or_none()


async def start_free_trial(session, club_id: int, now: datetime | None = None) -> ClubSubscriptions | None:
    """
    Put a new club on FREE_TRIAL_PLAN_KEY for FREE_TRIAL_DAYS: no card, no
    Razorpay. Called when a club becomes able to use the dashboard -- an
    admin approving its application, or an admin creating it -- so the days
    are not spent waiting for approval.

    Returns the row, or None when nothing was started: the club has had a
    trial before (any row, ever), already has a plan that holds (a comp, a
    paid subscription), or the platform has no such plan. Idempotent.
    Flushes; the caller commits.
    """
    now = now or _now()
    plan = await plan_by_key(session, FREE_TRIAL_PLAN_KEY)
    if plan is None or await trial_used(session, club_id):
        return None
    row = await get_club_subscription(session, club_id, for_update=True)
    if row is not None and (is_entitled(row, now) or live_at_razorpay(row) or comp_live(row, now)):
        return None
    if row is None:
        row = ClubSubscriptions(club_id=club_id)
        session.add(row)
    clear_comp(row)
    clear_grace(row)
    row.plan_id = plan.id
    row.plan = plan
    row.trial_plan_id = plan.id
    row.cycle = BillingCycle.monthly
    row.status = SubscriptionStatus.trial
    row.mrr_paise = 0
    row.price_paise = 0
    row.razorpay_subscription_id = None
    row.last_event_at = None
    row.last_failure_reason = None
    row.pending_since = None
    row.previous_state = None
    row.authenticated_at = None
    row.activated_at = None
    row.cancel_at_period_end = False
    row.cancel_requested_at = None
    row.trial_started_at = now
    row.trial_ends_at = now + timedelta(days=FREE_TRIAL_DAYS)
    row.current_period_end = row.trial_ends_at
    row.trial_reminded_at = None
    await session.flush()
    return row


def end_free_trial(subscription: ClubSubscriptions, now: datetime | None = None) -> str:
    """
    The free trial is over (its date passed, or an admin ended it): the club
    is on the paid plan it picked during it, or Free. Returns "chosen_plan"
    when a plan it picked now holds, "free" otherwise. Never touches a
    Razorpay subscription: a picked plan bills from the date it was given.
    """
    now = now or _now()
    if subscription.trial_ends_at is None or subscription.trial_ends_at > now:
        subscription.trial_ends_at = now
    subscription.trial_plan_id = None
    if subscription.razorpay_subscription_id is None and _status(subscription.status) == SubscriptionStatus.trial:
        # Nothing picked: the row that carried the trial grants nothing now.
        subscription.status = SubscriptionStatus.cancelled
        subscription.mrr_paise = 0
        subscription.current_period_end = subscription.trial_ends_at
        return "free"
    if subscription.razorpay_subscription_id and _status(subscription.status) == SubscriptionStatus.trial:
        # Razorpay's own trial for the picked plan ends with ours.
        subscription.current_period_end = subscription.trial_ends_at
    return "chosen_plan" if is_entitled(subscription, now) else "free"


async def grant_enterprise_trial(
    session, *, club_id: int, plan: Plans, days: int, granted_by: int | None, now: datetime | None = None
) -> ClubSubscriptions:
    """
    Lay `plan` (Enterprise) over the club for `days` from now. What the club
    has underneath -- a paid subscription, a free trial, nothing -- is left as
    it is, and is what it has again when this ends. Granting again replaces
    the end date. Flushes; the caller commits.
    """
    now = now or _now()
    await _live_club(session, club_id)
    row = await get_club_subscription(session, club_id, for_update=True)
    if row is None:
        # A club on Free has no row: one that grants nothing carries the trial.
        free = await plan_by_key(session, DEFAULT_PLAN_KEY)
        row = ClubSubscriptions(
            club_id=club_id, plan_id=(free or plan).id, cycle=BillingCycle.monthly,
            status=SubscriptionStatus.cancelled, mrr_paise=0, price_paise=0, current_period_end=now,
        )
        session.add(row)
    if not enterprise_trial_live(row, now):
        row.enterprise_trial_started_at = now
    row.enterprise_trial_plan_id = plan.id
    row.enterprise_trial_ends_at = now + timedelta(days=days)
    row.enterprise_trial_by = granted_by
    row.enterprise_trial_reminded_at = None
    await session.flush()
    return row


def end_enterprise_trial(subscription: ClubSubscriptions, now: datetime | None = None) -> None:
    """The Enterprise trial is over: the club is back on what it had."""
    now = now or _now()
    if subscription.enterprise_trial_ends_at is None or subscription.enterprise_trial_ends_at > now:
        subscription.enterprise_trial_ends_at = now
    subscription.enterprise_trial_plan_id = None
    subscription.enterprise_trial_reminded_at = None


async def plan_after_trials(session, subscription: ClubSubscriptions, now: datetime | None = None) -> Plans | None:
    """The plan the club is on once an Enterprise trial is put away: its free
    trial's if that is still running, what its row grants, or the default."""
    now = now or _now()
    if free_trial_live(subscription, now):
        return await session.get(Plans, subscription.trial_plan_id)
    if is_entitled(subscription, now) and subscription.plan_id:
        return await session.get(Plans, subscription.plan_id)
    return await plan_by_key(session, DEFAULT_PLAN_KEY)
