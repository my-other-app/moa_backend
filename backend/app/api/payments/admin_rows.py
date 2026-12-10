"""What the admin payments list (M2) says about each row beyond the payment
itself (batch 16): what it bought, the club the money is for, what kind of
payment it is, and where a refund goes back to.

- `kind`: "ticket" (only a ticket), "store" (only store pieces) or
  "ticket_and_store" (both on one payment), from the payment's own split
  (ticket_amount / merch_amount; a payment from before the split is all
  ticket). Every payment in this list is an event registration's: plan
  charges and message credits are not PaymentLogs rows.
- `for_label`: the event's name and what was bought: "Flutter Forward
  Kochi · ticket"; with store pieces, their names (batch 17): "Pitch Night
  #5 · T-shirt", "· T-shirt + Stickers", "· T-shirt + 2 more", "· ticket +
  T-shirt". The names are the store order lines of the registration (the
  orders not cancelled; all of them when every one is), as the line kept
  them at the sale (`item_name`). "merch" stands in when no line is found.
  Null when the registration, or its event, is gone.
- `club`: {id, name} of the event's host, the club the money is for.
- `refund_to`: where Razorpay sends a refund, from what it said about the
  payment: "UPI · ••21" (the last two characters of the UPI id's name part),
  "Card · ••4242" (its last four), "Net banking · HDFC", "Wallet · paytm";
  null when Razorpay said nothing to name it by.

The event and club come from the registration the order paid for (the
payload's `event_registration_id`), never the payload's own `event_id`, as
payments.handlers.event_for_payload does. Two primary-key reads for a page,
whatever its size, and one more for the store pieces' names (only when the
page has a store payment): the lines of those registrations' orders, on
ix_event_store_orders_registration_id and the lines' order_id index."""
from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy import select

METHOD_NAMES = {"upi": "UPI", "card": "Card", "netbanking": "Net banking", "wallet": "Wallet", "emi": "EMI"}
KIND_WORDS = {"ticket": "ticket", "store": "merch", "ticket_and_store": "ticket + merch"}


def kind_of(ticket_amount, merch_amount, amount) -> str:
    merch = float(merch_amount or 0)
    ticket = float(amount or 0) - merch if ticket_amount is None else float(ticket_amount)
    if merch > 0 and ticket > 0:
        return "ticket_and_store"
    return "store" if merch > 0 else "ticket"


def refund_to(method: Optional[str], details: Optional[dict]) -> Optional[str]:
    """"UPI · ••21" and the like (module docstring), or None."""
    details = details if isinstance(details, dict) else {}
    name = METHOD_NAMES.get(method or "", None)
    if method == "upi":
        vpa = str(details.get("vpa") or "").strip()
        handle = vpa.split("@", 1)[0]
        return f"UPI · ••{handle[-2:]}" if len(handle) >= 2 else None
    if method in ("card", "emi"):
        card = details.get("card") if isinstance(details.get("card"), dict) else {}
        last4 = str(card.get("last4") or details.get("last4") or "").strip()
        return f"{name} · ••{last4}" if last4 else None
    if method == "netbanking":
        bank = str(details.get("bank") or "").strip()
        return f"Net banking · {bank}" if bank else None
    if method == "wallet":
        wallet = str(details.get("wallet") or "").strip()
        return f"Wallet · {wallet}" if wallet else None
    return None


def pieces_label(names: list[str]) -> Optional[str]:
    """"T-shirt", "T-shirt + Stickers", "T-shirt + 2 more"; None for none."""
    names = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
    if not names:
        return None
    if len(names) <= 2:
        return " + ".join(names)
    return f"{names[0]} + {len(names) - 1} more"


async def _piece_names(session, reg_ids: set) -> dict:
    """{registration id: [item names]}: the lines of its store orders, oldest
    order first; the cancelled orders only when there are no others."""
    from app.api.store.models import EventStoreOrderLines as L, EventStoreOrders as O

    if not reg_ids:
        return {}
    rows = (await session.execute(
        select(O.registration_id, O.status, L.item_name)
        .join(L, L.order_id == O.id)
        .where(O.registration_id.in_(reg_ids))
        .order_by(O.registration_id, O.created_at, O.id, L.id)
    )).all()
    kept: dict = {}
    dropped: dict = {}
    for reg_id, status, name in rows:
        (dropped if status == "cancelled" else kept).setdefault(reg_id, []).append(name)
    return {r: kept.get(r) or dropped.get(r) or [] for r in set(kept) | set(dropped)}


def _registration_id(order) -> Optional[uuid.UUID]:
    raw = ((order.payload if order is not None else None) or {}).get("event_registration_id")
    try:
        return uuid.UUID(str(raw)) if raw else None
    except (TypeError, ValueError, AttributeError):
        return None


async def extras(session, rows) -> dict:
    """{payment log id: {for_label, club, kind, refund_to}} for a page of rows."""
    from app.api.clubs.models import Clubs
    from app.api.events.models import EventRegistrationsLink as R, Events

    reg_of = {row.id: _registration_id(row.order) for row in rows}
    reg_ids = {r for r in reg_of.values() if r is not None}
    event_of: dict = {}
    if reg_ids:
        event_of = dict((await session.execute(
            select(R.id, R.event_id).where(R.id.in_(reg_ids)).execution_options(include_deleted=True)
        )).all())
    event_ids = {e for e in event_of.values() if e is not None}
    events: dict = {}
    if event_ids:
        for eid, name, club_id, club_name in (await session.execute(
            select(Events.id, Events.name, Clubs.id, Clubs.name)
            .outerjoin(Clubs, Clubs.id == Events.club_id)
            .where(Events.id.in_(event_ids)).execution_options(include_deleted=True)
        )).all():
            events[eid] = (name, {"id": club_id, "name": club_name} if club_id is not None else None)
    kinds = {row.id: kind_of(row.ticket_amount, row.merch_amount, row.amount) for row in rows}
    store_regs = {reg_of[i] for i, k in kinds.items() if k != "ticket" and reg_of[i] is not None}
    pieces = await _piece_names(session, store_regs)
    out = {}
    for row in rows:
        kind = kinds[row.id]
        name, club = events.get(event_of.get(reg_of[row.id]), (None, None))
        what = KIND_WORDS[kind]
        named = pieces_label(pieces.get(reg_of[row.id], [])) if kind != "ticket" else None
        if named:
            what = named if kind == "store" else f"ticket + {named}"
        out[row.id] = {
            "kind": kind,
            "for_label": f"{name} · {what}" if name else None,
            "club": club,
            "refund_to": refund_to(row.payment_method, row.payment_details),
        }
    return out
