"""Batch 13 item 2 (club F1.5): the cancellation email's delivered and
bounced counts on GET /events/{id}/cancel `notice`."""
from sqlalchemy import select

from app.api.club_ops.models import EventCancellations
from app.api.deliveries.models import DeliveryOutcome
from app.api.emails.models import MessageDeliveries
from tests.test_event_cancel import _cancel, _url, world  # noqa: F401 - the fixture


async def test_the_notice_counts_delivered_and_bounced(client, session, world):  # noqa: F811
    before = (await client.get(_url(world), headers=world.h)).json()["notice"]
    assert before["email_delivered"] == 0 and before["email_bounced"] == 0

    r = await _cancel(client, world, expected_registrations=4, expected_refund_total=250)
    assert r.status_code == 200, r.text
    c = await session.scalar(select(EventCancellations).where(EventCancellations.event_id == world.event.id))
    rows = list((await session.scalars(select(MessageDeliveries).where(MessageDeliveries.message_id == c.message_id))).all())
    assert len(rows) == 4
    for row, outcome in zip(rows, (DeliveryOutcome.delivered, DeliveryOutcome.read, DeliveryOutcome.bounced, None)):
        row.outcome = outcome
    await session.commit()

    notice = (await client.get(_url(world), headers=world.h)).json()["notice"]
    assert notice["email_delivered"] == 2 and notice["email_bounced"] == 1
