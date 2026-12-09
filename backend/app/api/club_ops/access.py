"""Who is acting, and whether they may move the club's money.

A team member's role is held by the role rules on every request
(club_access.policy: an event's payments, refunds and cancelling are money,
which only the owner and admins have). What those rules cannot see is the
MyOtherApp admin behind a request: an admin signed in as themselves, or an
admin acting as the club (impersonation). Giving a guest's money back needs
the admin role that manages money (MANAGE_MONEY), whichever way the admin
came in -- the same capability the admin portal's own refund asks for.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from fastapi import Request, status
from sqlalchemy import select

from app.api.events.access import is_admin_user
from app.response import CustomHTTPException


@dataclass
class Actor:
    user: object
    member: Optional[object] = None
    impersonated_by: Optional[int] = None

    @property
    def user_id(self) -> Optional[int]:
        return getattr(self.user, "id", None)

    @property
    def member_id(self) -> Optional[int]:
        return getattr(self.member, "id", None)

    @property
    def name(self) -> str:
        if self.member is not None:
            return (self.member.full_name or self.member.email or "A team member")[:120]
        if self.impersonated_by:
            return "MyOtherApp support"
        if is_admin_user(self.user):
            return "MyOtherApp"
        return (getattr(self.user, "full_name", None) or "The club")[:120]

    def details(self) -> dict:
        return {"member_id": self.member_id, "impersonated_by": self.impersonated_by}


def actor_of(request: Optional[Request], user) -> Actor:
    from app.api.club_access import service as club_access
    from app.api.subscriptions import gates

    member = club_access.current_member(request) if request is not None else None
    return Actor(user=user, member=member, impersonated_by=gates.impersonated_by())


def _refuse(message: str) -> CustomHTTPException:
    return CustomHTTPException(status.HTTP_403_FORBIDDEN, message=message, error_code="INSUFFICIENT_ADMIN_ROLE")


async def require_money(session, actor: Actor) -> None:
    """An admin, or an admin acting as the club, must be one who manages money."""
    from app.api.users.models import Users
    from app.core.auth.permissions import MANAGE_MONEY, can

    if is_admin_user(actor.user) and not can(actor.user, MANAGE_MONEY):
        raise _refuse("Your admin role cannot give money back")
    if actor.impersonated_by:
        admin = await session.scalar(select(Users).where(Users.id == actor.impersonated_by))
        if admin is None or not can(admin, MANAGE_MONEY):
            raise _refuse("Your admin role cannot give money back")


# ─── Batch 4 H, as changed by batch 9: who may refund a guest ───────────
#
# Owner (8-9 Dec): admins MAY refund tickets and store orders, but only
# payments taken through MyOtherApp's own Razorpay, only with the money role
# (owner or finance), always with a reason, and the refund comes off the
# club's next payout (the batch 7 balance). A payment taken on the club's own
# Razorpay is the club's to refund: 403 CLUBS_REFUND for every admin, on
# every route, whatever the runtime switch says.

CLUBS_REFUND_MESSAGE = ("Clubs refund their own guests from their dashboard; MyOtherApp's team does not give ticket or store "
                        "money back.")
OWN_KEYS_MESSAGE = ("This payment was taken on the club's own Razorpay, so only the club can refund it, from its "
                    "dashboard.")


def admin_refunds_on() -> bool:
    from app.api.admin_ops import runtime

    return bool(runtime.switch("admin_ticket_refunds"))


def _clubs_refund(message: str = CLUBS_REFUND_MESSAGE) -> CustomHTTPException:
    return CustomHTTPException(status.HTTP_403_FORBIDDEN, error_code="CLUBS_REFUND", message=message)


def on_club_keys(order) -> bool:
    """The payment went to the club's own Razorpay (null gateway: ours)."""
    return bool(getattr(order, "payment_gateway_id", None))


def refuse_admin_refund(order=None) -> None:
    """403 CLUBS_REFUND for an admin's ticket or store refund: always for a
    payment on the club's own keys (`order`), and for every payment while the
    runtime switch `admin_ticket_refunds` is off (an off switch for the
    owner; batch 9 turned its default on)."""
    if order is not None and on_club_keys(order):
        raise _clubs_refund(OWN_KEYS_MESSAGE)
    if not admin_refunds_on():
        raise _clubs_refund()


def is_admin_actor(actor: Actor) -> bool:
    return bool(is_admin_user(actor.user) or actor.impersonated_by)


def refuse_admin_actor_refund(actor: Actor) -> None:
    """The switch half, for a club's money route when an admin calls it,
    directly or acting as the club. The route then checks the payments
    themselves (refuse_admin_actor_own_keys)."""
    if is_admin_actor(actor):
        refuse_admin_refund()


async def refuse_admin_actor_own_keys(session, actor: Actor, *, payment_log_ids=None, event_id: Optional[int] = None) -> None:
    """403 CLUBS_REFUND when an admin (directly or acting as the club) would
    refund a payment taken on the club's own keys: these payments, or, for a
    cancel, any captured payment of the event. Nothing for the club itself."""
    if not is_admin_actor(actor):
        return
    from sqlalchemy import exists

    from app.api.events.models import EventRegistrationsLink as Reg
    from app.api.payments.models import PaymentLogs, PaymentOrders, PaymentStatus

    q = (
        select(PaymentLogs.id).join(PaymentOrders, PaymentOrders.id == PaymentLogs.order_id)
        .where(PaymentOrders.payment_gateway_id.isnot(None))
    )
    if payment_log_ids is not None:
        q = q.where(PaymentLogs.id.in_(list(payment_log_ids)))
    elif event_id is not None:
        q = q.join(Reg, Reg.payment_receipt == PaymentOrders.receipt).where(
            Reg.event_id == event_id, PaymentLogs.status == PaymentStatus.captured)
    else:
        return
    if await session.scalar(select(exists(q))):
        raise _clubs_refund(OWN_KEYS_MESSAGE)
