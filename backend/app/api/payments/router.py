import hashlib
import json
import logging
import uuid
from datetime import date, datetime
from functools import lru_cache

from fastapi.encoders import jsonable_encoder
from limits import parse
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from pydantic import Field
from app.config import settings
from app.api.payments.schemas import (
    OrderCreateRequest,
    OrderCreateResponse,
    PaymentVerifyRequest,
    PaymentVerifyResponse,
)
from app.core.auth.dependencies import AdminAuth, DependsAuth
from app.core.auth.permissions import MoneyAuth
from app.db.core import SessionDep
from app.api.payments.models import PaymentStatus
from app.core.response.base_model import CustomBaseModel
from app.core.response.pagination import (
    PaginatedResponse,
    PaginationParams,
    paginated_response,
)
from app.api.payments import service
from app.api.audit import service as audit
from app.response import CustomHTTPException


router = APIRouter(prefix="/payments", tags=["payments"])
logger = logging.getLogger(__name__)


#: Errors from making an order that are refused before anything is written,
#: passed on as they are.
_ORDER_ERRORS_SHOWN = {"UPDATE_APP_TO_PAY", "GATEWAY_UNAVAILABLE"}


@router.post("/orders", summary="Create a new payment order")
async def create_order(
    request: OrderCreateRequest,
    session: SessionDep,
    user: DependsAuth,
    checkout: int | None = Query(
        None,
        description=(
            "2 from a client that opens checkout with the order's own key_id. Without it, an "
            "order on a club's own Razorpay account answers 409 UPDATE_APP_TO_PAY."
        ),
    ),
) -> OrderCreateResponse:
    """
    The Razorpay order to open checkout with. `key_id` is the publishable key
    of the account the order was made on and `gateway` says whose it is:
    "platform", or "club" for a club's own Razorpay account.

    Only for the registration's holder: its account, or the guest session
    the form or a claim link handed out (handlers._pays_for). Anyone else
    gets 404 REGISTRATION_NOT_FOUND, as for an id nobody has.
    """
    from app.api.payment_gateways import service as gateways

    try:
        order = await service.create_razorpay_order(
            session=session,
            source=request.source,
            payload=request.payload,
            user_id=user.id,
            checkout_version=checkout,
        )
        data = jsonable_encoder(order)
        data.update(await gateways.checkout_fields(session, order))
        return data

    except CustomHTTPException as e:
        if e.error_code in _ORDER_ERRORS_SHOWN or e.status_code < 500:
            # Refused before anything was written: a refusal the client is
            # meant to read (409 ALREADY_PAID, 422 NOTHING_TO_PAY, 404
            # REGISTRATION_NOT_FOUND, a 400 naming the payload's missing
            # fields), not a failure. These all came back as 500 "Failed to
            # create order".
            raise
        await session.rollback()
        # The cause goes to the log, never to the client: it can carry the
        # gateway's own error text, a query or a key's name.
        logger.error("creating a payment order failed: %s %s", e.status_code, e.message)
        raise CustomHTTPException(status_code=500, message="Failed to create order", error_code="ORDER_FAILED")
    except Exception:
        await session.rollback()
        logger.exception("creating a payment order failed")
        raise CustomHTTPException(status_code=500, message="Failed to create order", error_code="ORDER_FAILED")


#: Verify needs no session (the app sends it without one) and asks Razorpay,
#: with the keys of the account an order was made on, about any payment id
#: sent for a known order: limited per order -- one checkout and its retries --
#: and per address at a ceiling sized for a campus paying behind one Wi-Fi
#: address after a bulk confirmation, so a flood cannot spend the Razorpay
#: quota real checkouts need.
VERIFY_PER_ORDER = "20/minute"
VERIFY_PER_ADDRESS = "120/minute"


@lru_cache(maxsize=None)
def _rate(text: str):
    return parse(text)


def _count_verify(request: Request, razorpay_order_id: str) -> None:
    """One verify, counted against both limits; 429 RATE_LIMITED when over."""
    from app.core.net import client_address
    from app.core.rate_limit import limiter

    if not limiter.enabled:
        return
    for rate, scope, who in (
        (VERIFY_PER_ORDER, "payments:verify:order", (razorpay_order_id or "")[:64]),
        (VERIFY_PER_ADDRESS, "payments:verify:address", client_address(request) or "unknown"),
    ):
        if not limiter.limiter.hit(_rate(rate), scope, who):
            raise CustomHTTPException(
                429, message="Too many payment checks in a short time. Wait a minute and try again.",
                error_code="RATE_LIMITED", errors={"retry_after": 60},
            )


@router.post("/verify", summary="Verify a payment")
async def verify_payment(
    request: Request,
    body: PaymentVerifyRequest,
    session: SessionDep,
    background_tasks: BackgroundTasks,
) -> PaymentVerifyResponse:
    """What checkout says was paid, asked of Razorpay and applied. Limited per
    order and per address (VERIFY_PER_ORDER, VERIFY_PER_ADDRESS): 429
    RATE_LIMITED; the webhook applies the payment meanwhile."""
    from razorpay.errors import BadRequestError

    from app.api.payment_gateways import service as gateways

    _count_verify(request, body.razorpay_order_id)
    try:
        payment = await service.verify_razorpay_payment(
            session=session,
            razorpay_order_id=body.razorpay_order_id,
            razorpay_payment_id=body.razorpay_payment_id,
            background_tasks=background_tasks,
        )
    except BadRequestError as exc:
        if gateways.is_auth_error(exc):
            raise
        # Razorpay has no such payment: an answer, not a crash. Nothing was
        # kept; the request's session goes without a commit.
        raise CustomHTTPException(404, message="Payment not found", error_code="PAYMENT_NOT_FOUND")

    if not payment:
        raise CustomHTTPException(404, message="Payment not found", error_code="PAYMENT_NOT_FOUND")
    if payment.refund_reason == service.REGISTRATION_REMOVED:
        # Recorded and given back (service.apply_payment), but there is no
        # ticket: not an answer a checkout may show as a success, as it once
        # was a 400 before the money was recorded at all.
        raise CustomHTTPException(
            409, message="This registration was cancelled before the payment went through. "
            "The payment is being refunded in full.",
            error_code="REGISTRATION_REMOVED", errors={"payment_status": payment.status.value},
        )

    return {
        "payment_status": payment.status.value,
        # payment.amount / order.amount are already rupees (Numeric columns).
        "payment_amount": float(payment.amount),
        "remining_amount": float(payment.order.amount - payment.amount),
        "payment_method": payment.payment_method,
    }


class AdminRefundIn(CustomBaseModel):
    #: Batch 9: required (owner). Optional in the model so a missing one is 422 REASON_REQUIRED, said plainly.
    reason: str | None = Field(None, max_length=300)


@router.post("/logs/{payment_log_id}/refund", summary="Refund a captured payment (admin, full refund only)")
async def refund_payment(
    payment_log_id: uuid.UUID,
    session: SessionDep,
    # Money leaving the platform needs the money capability (owner or finance).
    admin: MoneyAuth,
    request: Request = None,
    body: AdminRefundIn | None = None,
) -> dict:
    """Batch 9 (owner, 8-9 Dec): payments taken through MyOtherApp's
    Razorpay only (one on the club's own keys: 403 CLUBS_REFUND), with a
    `reason` (422 REASON_REQUIRED), off the club's next payout, audited."""
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload

    from app.api.club_ops.access import refuse_admin_refund
    from app.api.payments.models import PaymentLogs

    reason = " ".join(((body.reason if body else None) or "").split())
    found = await session.scalar(select(PaymentLogs).where(PaymentLogs.id == payment_log_id).options(joinedload(PaymentLogs.order)))
    refuse_admin_refund(found.order if found is not None else None)  # 403 CLUBS_REFUND: own keys, or switched off
    if len(reason) < 3:
        raise CustomHTTPException(422, message="Say why this payment is refunded.", error_code="REASON_REQUIRED",
                                  errors={"reason": "Required (3 to 300 characters)."})
    payment = await service.refund_payment(session, payment_log_id, reason=reason, by=admin.id)
    # Off the club's next payout at once (the batch 7 balance; platform payments only).
    from app.api.club_balance import service as balance

    await balance.post_payment_now(session, payment_log_id)
    # Money leaving the platform is the action most worth being able to
    # attribute later.
    await audit.record(
        session,
        actor=admin,
        action="payment.refund",
        entity_type="payment",
        entity_id=payment_log_id,
        summary=f"Refunded {payment.amount}",
        details={
            "amount": float(payment.amount or 0),
            "razorpay_payment_id": payment.razorpay_payment_id,
            "reason": reason,
        },
        request=request,
    )
    await session.commit()
    return {
        "payment_status": payment.status.value,
        "order_status": payment.order.status.value,
    }


@router.post("/webhook")
async def razorpay_webhook(request: Request, session: SessionDep):
    """The platform account's webhook. Its signature is checked over the
    body's bytes before anything in the body is read: an unsigned or
    tampered body is a 400, never parsed. A signed body that is not a JSON
    object is a 400 too. Without Razorpay's event id the body itself names
    the event (a hash of it), so a delivery repeated is still one event."""
    from app.api.payment_gateways import service as gateways

    webhook_signature = request.headers.get("X-Razorpay-Signature", "")
    raw = await request.body()
    if not gateways.signature_ok(raw, webhook_signature, settings.RAZORPAY_WEBHOOK_SECRET):
        raise HTTPException(status_code=400, detail="Invalid webhook signature")
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        raise CustomHTTPException(status_code=400, message="Invalid payload")
    if not isinstance(payload, dict):
        raise CustomHTTPException(status_code=400, message="Invalid payload")
    event_id = request.headers.get("X-Razorpay-Event-Id") or ("body:" + hashlib.sha256(raw).hexdigest()[:40])

    try:
        return await service.handle_razorpay_webhook(
            session, event_id=event_id, data=payload, signature=webhook_signature
        )
    except service.WebhookBusy:
        # Another delivery of this event is being applied: Razorpay tries again later.
        raise CustomHTTPException(status_code=409, message="This event is being applied; deliver it again.", error_code="WEBHOOK_BUSY")


@router.post("/webhook/club/{webhook_token}", summary="Razorpay webhook for a club's own account")
async def club_razorpay_webhook(webhook_token: str, request: Request, session: SessionDep):
    """
    The webhook a club adds in its own Razorpay account, at the URL its
    payment settings show. Signed with that gateway's own webhook secret; the
    events are hints only (service.handle_club_webhook). Never logged with
    the whole token.
    """
    from app.api.payment_gateways import crypto
    from app.api.payment_gateways import service as gateways

    gateway = await gateways.by_webhook_token(session, webhook_token)
    if gateway is None:
        raise CustomHTTPException(status_code=404, message="Not found")

    raw = await request.body()
    signature = request.headers.get("X-Razorpay-Signature", "")
    try:
        secret = crypto.decrypt(gateway.webhook_secret_enc)
    except crypto.Unavailable:
        logger.error("Club webhook %s: the webhook secret cannot be read", gateways.token_hint(webhook_token))
        raise CustomHTTPException(status_code=503, message="Unavailable", error_code="GATEWAY_UNAVAILABLE")
    if not gateways.signature_ok(raw, signature, secret):
        logger.warning("Club webhook %s: bad signature", gateways.token_hint(webhook_token))
        await gateways.bad_signature(session, gateway)
        await session.commit()
        raise CustomHTTPException(status_code=400, message="Invalid webhook signature", error_code="BAD_SIGNATURE")

    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        raise CustomHTTPException(status_code=400, message="Invalid payload")
    if not isinstance(data, dict):
        raise CustomHTTPException(status_code=400, message="Invalid payload")
    event_id = request.headers.get("X-Razorpay-Event-Id") or (
        "body:" + hashlib.sha256(raw).hexdigest()[:40]
    )
    try:
        outcome = await service.handle_club_webhook(
            session, gateway, data, event_id=event_id, signature=signature
        )
    except service.ClubWebhookRetry:
        raise CustomHTTPException(
            status_code=502, message="Couldn't confirm the payment with Razorpay; deliver it again.",
            error_code="RAZORPAY_UNREACHABLE",
        )
    except service.WebhookBusy:
        raise CustomHTTPException(status_code=409, message="This event is being applied; deliver it again.", error_code="WEBHOOK_BUSY")
    return {"status": outcome}


class AdminPaymentUser(CustomBaseModel):
    id: int | None = Field(None)
    full_name: str | None = Field(None)
    email: str | None = Field(None)


class AdminPaymentResponse(CustomBaseModel):
    id: uuid.UUID = Field(...)
    razorpay_payment_id: str | None = Field(None)
    status: str = Field(...)
    amount: float = Field(0)
    payment_method: str | None = Field(None)
    created_at: datetime = Field(...)
    order_id: uuid.UUID | None = Field(None)
    razorpay_order_id: str | None = Field(None)
    receipt: str | None = Field(None)
    order_status: str | None = Field(None)
    user: AdminPaymentUser | None = Field(None)
    # Only a captured payment can be refunded; surfacing it here saves the UI
    # re-deriving the rule and getting it wrong.
    is_refundable: bool = Field(False)
    #: Whose Razorpay account took the money: "platform", or "club" for a
    #: club's own (gateway_id is then its payment gateway).
    gateway: str = Field("platform")
    gateway_id: int | None = Field(None)
    #: What it bought: the ticket's part and the store's (merch). A payment
    #: from before the split reads as all ticket.
    ticket_amount: float = Field(0)
    merch_amount: float = Field(0)
    #: How a refunded one was given back: auto, admin, club, self_cancel or
    #: razorpay (its dashboard); null when not refunded or not known.
    refund_method: str | None = Field(None)
    #: Batch 16 (admin M2; app/api/payments/admin_rows.py): what it bought
    #: ("Flutter Forward Kochi · ticket"), the host club the money is for
    #: ({id, name}), its kind (ticket, store or ticket_and_store), and where a
    #: refund goes back to ("UPI · ••21"; null when Razorpay named nothing).
    for_label: str | None = Field(None)
    club: dict | None = Field(None)
    kind: str | None = Field(None)
    refund_to: str | None = Field(None)


class AdminPaymentSums(CustomBaseModel):
    """The rows found (every page), summed: all of it, the tickets' part and
    the store's."""
    amount: float = Field(0)
    ticket: float = Field(0)
    store: float = Field(0)


class AdminPaymentsPage(PaginatedResponse[AdminPaymentResponse]):
    sums: AdminPaymentSums = Field(default_factory=AdminPaymentSums)


@router.get("/admin/list", summary="List payments (admin)")
async def list_payments_admin(
    request: Request,
    session: SessionDep,
    pagination: PaginationParams,
    admin: AdminAuth,
    status: str | None = Query(None, description="captured, refunded, failed, ..."),
    search: str | None = Query(None, description="Payment, order or receipt id"),
    user_id: int | None = Query(None),
    gateway: str | None = Query(None, description="platform or club: whose Razorpay account took it"),
    sort: str | None = Query(None, pattern="^(date|amount|status)$", description="date (default, newest first), amount or status"),
    order: str | None = Query(None, pattern="^(asc|desc)$"),
    source: str | None = Query(None, pattern="^(ticket|store)$", description="ticket or store: what the payment bought"),
    since: date | None = Query(None, description="Batch 16: payments made on or after this India day (YYYY-MM-DD)"),
) -> AdminPaymentsPage:
    """
    Every payment. There was no list endpoint at all, so the refund route
    required an id an admin had no way to find.
    """
    rows, total, sums = await service.list_payments(
        session,
        status=status,
        search=search,
        user_id=user_id,
        limit=pagination.limit,
        offset=pagination.offset,
        gateway=gateway,
        sort=sort,
        order=order,
        source=source,
        since=since,
    )
    from app.api.payments import admin_rows

    more = await admin_rows.extras(session, rows)
    items = [
        AdminPaymentResponse(
            id=row.id,
            razorpay_payment_id=row.razorpay_payment_id,
            status=row.status.value if hasattr(row.status, "value") else str(row.status),
            amount=float(row.amount or 0),
            payment_method=row.payment_method,
            created_at=row.created_at,
            order_id=row.order_id,
            razorpay_order_id=row.order.razorpay_order_id if row.order else None,
            receipt=row.order.receipt if row.order else None,
            order_status=(
                row.order.status.value
                if row.order and hasattr(row.order.status, "value")
                else None
            ),
            user=(
                AdminPaymentUser(
                    id=row.order.user.id,
                    full_name=row.order.user.full_name,
                    email=row.order.user.email,
                )
                if row.order and row.order.user
                else None
            ),
            is_refundable=row.status == PaymentStatus.captured,
            gateway="club" if row.order and row.order.payment_gateway_id else "platform",
            gateway_id=row.order.payment_gateway_id if row.order else None,
            ticket_amount=float(row.amount or 0) if row.ticket_amount is None else float(row.ticket_amount),
            merch_amount=float(row.merch_amount or 0),
            refund_method=row.refund_method,
            **more[row.id],
        )
        for row in rows
    ]
    page = paginated_response(items, request, schema=AdminPaymentResponse, total=total)
    return AdminPaymentsPage(
        limit=page.limit, offset=page.offset, total=page.total, next=page.next, items=page.items,
        sums=AdminPaymentSums(**sums),
    )


@router.get("/admin/totals", summary="Payment totals (admin)")
async def payment_totals_admin(session: SessionDep, admin: AdminAuth) -> dict:
    return await service.get_payment_totals(session)
