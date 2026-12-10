"""Batch 13 (website W2.1, "From ₹299"): fee_from / fee_from_paise /
has_multiple_prices on the discover event cards, from one grouped read of
the page's ticket types (discover.service.ticket_prices)."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.discover import service as discover
from app.api.events.models import Events
from app.api.ticketing.models import TicketTypes

NOW = datetime.now(timezone.utc)


async def _cards(session, ids):
    rows = list((await session.scalars(select(Events).options(selectinload(Events.club), selectinload(Events.category))
                                       .where(Events.id.in_(ids)).order_by(Events.id))).all())
    return {c["id"]: c for c in await discover.cards(session, rows, NOW)}


async def test_fee_from_reads_the_types_on_sale(session, make_club, make_event):
    owner, club = await make_club(name="Price Club", email="price-club@example.com")
    when = dict(event_datetime=NOW + timedelta(days=3))
    tiers = await make_event(club=club, created_by=owner, name="Tiers", has_fee=True, reg_fee=499, **when)
    one = await make_event(club=club, created_by=owner, name="One price", has_fee=True, reg_fee=150, **when)
    free = await make_event(club=club, created_by=owner, name="Free", **when)
    for name, price, extra in (("Student", 299, {}), ("General", 499, {}), ("Secret", 99, {"is_hidden": True}),
                               ("Early", 50, {"sales_end": NOW - timedelta(days=1)})):
        session.add(TicketTypes(event_id=tiers.id, name=name, price=price, **extra))
    await session.commit()

    cards = await _cards(session, [tiers.id, one.id, free.id])
    assert (cards[tiers.id]["fee_from"], cards[tiers.id]["fee_from_paise"], cards[tiers.id]["has_multiple_prices"]) == (299.0, 29900, True)
    # No ticket types: the event's own fee.
    assert (cards[one.id]["fee_from"], cards[one.id]["has_multiple_prices"]) == (150.0, False)
    assert (cards[free.id]["fee_from"], cards[free.id]["has_multiple_prices"]) == (None, False)
