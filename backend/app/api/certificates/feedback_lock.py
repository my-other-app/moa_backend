"""Certificate after feedback: the lock lifts when the survey closes (batch 10, owner).

Batch 9 locked an issued certificate until its guest sent the event's
feedback, so a guest who never answered never got one. The owner's answer:
the lock lifts for everyone when the event's survey closes.

The survey's links never expire (live.service.survey_open), so "closes"
here is the feedback window: SURVEY_OPEN_DAYS after the survey went out
(`sent_at`), else after it was due to go out by itself (`due_at`), else
after the event's end when it has no survey. Answers sent later are still
taken; only the lock is about the window.

Every minute, beside the feedback sweep (live.service.sweep_loop), the
events still locked (ix_events_cert_lock_open, a handful) whose window has
passed are lifted: `events.certificate_unlocked_at` is set, which every
check of the lock reads (events.certificates.locks), the change is audited
(`club.event.certificate_unlocked`, no actor: the system), and, when the
club has already sent this event's certificates, the guests who were
waiting are queued as one send (deliveries, "unsent" only, so nobody gets
a second copy). Turning the switch on again puts the lock back.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import joinedload

from app.api.events.models import EventRegistrationsLink, Events
from app.api.live.models import FeedbackSurveys

logger = logging.getLogger(__name__)

#: How long the survey counts as open for the lock, from when it went out.
SURVEY_OPEN_DAYS = 7
SWEEP_BATCH = 50
QUEUE_CHUNK = 1000
ACTION = "club.event.certificate_unlocked"


def _ends_at(event: Events) -> datetime:
    return event.event_datetime + timedelta(hours=event.duration or 0)


def survey_closes_at(event: Events, survey: Optional[FeedbackSurveys]) -> Optional[datetime]:
    """When the lock lifts by itself: SURVEY_OPEN_DAYS after the survey went
    out, or was due to, or after the event's end without a survey."""
    opened = None
    if survey is not None:
        opened = survey.sent_at or survey.due_at
    if opened is None:
        if event.event_datetime is None:
            return None
        opened = _ends_at(event)
    return opened + timedelta(days=SURVEY_OPEN_DAYS)


def due_query(now: datetime, limit: int = SWEEP_BATCH):
    """The locked events whose window has passed: the few rows of
    ix_events_cert_lock_open, with their survey through its unique event_id."""
    cutoff = now - timedelta(days=SURVEY_OPEN_DAYS)
    ends = Events.event_datetime + func.coalesce(Events.duration, 0) * text("INTERVAL '1 hour'")
    S = FeedbackSurveys
    return (
        select(Events).outerjoin(S, S.event_id == Events.id).options(joinedload(Events.club))
        .where(
            Events.certificate_after_feedback == True, Events.certificate_unlocked_at.is_(None),  # noqa: E712
            Events.is_deleted == False,  # noqa: E712
            or_(
                S.sent_at <= cutoff,
                and_(S.sent_at.is_(None), S.due_at <= cutoff),
                and_(S.sent_at.is_(None), S.due_at.is_(None), ends <= cutoff),
            ),
        )
        .order_by(Events.id).limit(limit)
    )


async def _waiting_ids(session, event_id: int) -> list:
    R = EventRegistrationsLink
    return list((await session.scalars(
        select(R.id).where(R.event_id == event_id, R.is_deleted == False,  # noqa: E712
                           R.certificate_issued_at.isnot(None), R.certificate_revoked_at.is_(None),
                           R.feedback_submitted_at.is_(None))
    )).all())


async def _sent_before(session, event_id: int) -> bool:
    from app.api.deliveries.models import Deliveries, DeliveryKind

    return await session.scalar(select(Deliveries.id).where(
        Deliveries.event_id == event_id, Deliveries.kind == DeliveryKind.certificate).limit(1)) is not None


async def lift(session, event: Events, now: datetime, *, closed_at: Optional[datetime] = None) -> dict:
    """Lift the event's lock for everyone, audit it, and mail the waiting
    guests' certificates if the club already sent the event's. Commits."""
    from app.api.audit import service as audit
    from app.api.deliveries import service as deliveries
    from app.api.deliveries.models import DeliveryKind

    waiting = await _waiting_ids(session, event.id)
    mail = bool(waiting) and await _sent_before(session, event.id)
    event.certificate_unlocked_at = now
    await audit.record(
        session, actor=None, action=ACTION, entity_type="event", entity_id=event.id,
        summary=f"Certificates unlocked for {event.name}: the survey closed"[:255],
        details={"reason": "survey_closed", "closed_at": closed_at.isoformat() if closed_at else None,
                 "waiting": len(waiting), "mailed": mail, "club_id": event.club_id},
    )
    await session.commit()
    if mail:
        for i in range(0, len(waiting), QUEUE_CHUNK):
            await deliveries.queue(session, event, DeliveryKind.certificate, registration_ids=waiting[i:i + QUEUE_CHUNK],
                                   only="unsent", send=True)
            await session.commit()
    return {"waiting": len(waiting), "mailed": mail}


async def sweep(session, now: datetime) -> int:
    """Every minute: lift the lock on events whose survey has closed. One
    that fails is rolled back and tried again next minute."""
    events = list((await session.scalars(due_query(now))).unique().all())
    ids = [(e.id, e) for e in events]
    done = 0
    for event_id, event in ids:
        try:
            event = await session.scalar(select(Events).options(joinedload(Events.club)).where(Events.id == event_id)
                                         .execution_options(populate_existing=True))
            if event is None or not event.certificate_after_feedback or event.certificate_unlocked_at is not None:
                continue
            survey = await session.scalar(select(FeedbackSurveys).where(FeedbackSurveys.event_id == event_id))
            await lift(session, event, now, closed_at=survey_closes_at(event, survey))
            done += 1
        except Exception:  # noqa: BLE001
            logger.exception("certificate unlock failed for event %s", event_id)
            await session.rollback()
    return done
