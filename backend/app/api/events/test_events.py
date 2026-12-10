"""Test events (batch 13, Figma F1.6): kept out of every platform figure.

A club marks an event as a test (`PUT /events/{id}/test`); the demo clubs'
events and the "[TEST] ..." events seeded before were marked by the
migration b13_event_is_test. The event itself works as any other: it is the
platform's numbers (the admin overview and trends, the front page's
cities, the feedback benchmark, commission and requests on the money
tiles) that leave it out.

The filters are anti-joins on ix_events_is_test (the few test events), so a
platform figure over registrations or payments pays one hashed lookup.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import String, cast, exists, select
from sqlalchemy.orm import aliased

from app.api.events.models import Events

SOURCES = ("club", "demo", "name_marker")

#: Over events themselves: the ones that count.
REAL_EVENT = Events.is_test == False  # noqa: E712


def _tests():
    return aliased(Events, name="test_event")


def not_test(event_id_col):
    """True unless `event_id_col` (an events.id column, nullable) names a
    test event. NOT EXISTS, so a NULL event (a plan, a store order) counts."""
    t = _tests()
    return ~exists().where(t.id == event_id_col, t.is_test == True)  # noqa: E712


def payment_not_test():
    """For PaymentLogs: its order's event (payload.event_id) is not a test.
    A payment with no event in its order (plans, credit packs) counts."""
    from app.api.payments.models import PaymentLogs, PaymentOrders

    t = _tests()
    return ~exists().where(
        PaymentOrders.id == PaymentLogs.order_id,
        cast(t.id, String) == PaymentOrders.payload["event_id"].as_string(),
        t.is_test == True,  # noqa: E712
    )


def test_ids_select():
    return select(Events.id).where(Events.is_test == True)  # noqa: E712


def state(event: Events) -> dict:
    return {"is_test": bool(getattr(event, "is_test", False)), "test_source": getattr(event, "test_source", None)}


async def set_test(session, event: Events, is_test: bool, *, user=None, request=None) -> dict:
    """The club's switch. Turning it off clears where it came from."""
    from app.api.audit import service as audit

    was = bool(event.is_test)
    if was == bool(is_test):
        return state(event)
    event.is_test = bool(is_test)
    event.test_source = "club" if is_test else None
    await audit.record(
        session, actor=user, action="event.test", entity_type="event", entity_id=event.id,
        summary=f"{'Marked' if is_test else 'Unmarked'} {event.name} as a test event"[:255],
        details={"from": was, "to": bool(is_test)}, request=request,
    )
    await session.commit()
    from app.api import admin_overview

    admin_overview.reset_cache()
    return state(event)


def label(source: Optional[str]) -> Optional[str]:
    return {"club": "Marked by the club", "demo": "A demo club's event", "name_marker": "Named [TEST]"}.get(source or "")
