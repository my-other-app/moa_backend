"""The club dashboard's message figures (batch 17, docs/scale/BATCH17.md).

- Each listed message's `stage` and `triggerMode`: of the template it was
  sent from (one read by primary key for the page). Null for a message typed
  in the composer (BROADCAST) or one whose template was deleted.
- The event's `summary` over every message, and the club's `thisMonth` over
  the current India calendar month (F4.1): the same keys,
  {messages, sends, guests, deliveredPct, readPct, failed}, plus `reads`,
  the counts behind `readPct` by channel.
- After the event (F4.4): drafts, feedback replies, the recommend score and
  unsubscribes since the thank-you.

What is counted

- messages: sends of the event's (or month's) messages, test sends left out.
- sends: their recipients (`messages.recipients`).
- guests: distinct people among their deliveries (a registration, or a
  request still under review).
- deliveredPct: delivered (or read) of what the providers reported on
  (delivered + bounced, complained or undelivered); while no provider has
  reported, what left us (sent of the sends). 0 when nothing went. The Emails
  page's `delivery_rate` (library_overview._figures) counts the same way.
- failed ("Did not arrive"): deliveries that failed or were given up on, or
  that the provider bounced, refused as spam or could not deliver.
- readPct (app + WhatsApp): read of reached, over
  - app: the per-person push notifications a club sends about the event
    (announcements and live updates, `notifications` of the
    announcements-page kinds), read once the person opened it in the app;
  - WhatsApp: the people of the club's WhatsApp broadcasts (about the event,
    or this month), reached once Meta took it (sent, delivered or read) and
    read on Meta's read receipt.
  Null when nothing was sent on either. Event emails go by email only, so
  an email's open (Resend's `email.opened`, the only open we record) is not
  in it; `reads.email` carries opens separately.

Every read is an aggregate on an index: messages on ix_messages_event_created,
deliveries on their message_id index, notifications on
ix_notifications_event_type_created, WhatsApp recipients on
ix_club_whatsapp_broadcast_recipients_due (by broadcast) or
ix_club_whatsapp_broadcast_recipients_sent (club, sent_at). No row is loaded.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from sqlalchemy import and_, func, or_, select

from app.api.deliveries.models import DeliveryOutcome as O
from app.api.deliveries.models import DeliveryStatus as S
from app.api.emails.models import EmailStage, EmailTemplates, MessageDeliveries, MessageKind, Messages
from app.api.events.models import Events

IST = timezone(timedelta(hours=5, minutes=30))
#: The announcements page's kinds: what a club pushes to its guests' phones.
APP_KINDS = ("club_announcement", "event_live_update")
WA_REACHED = ("sent", "delivered", "read")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def month_bounds(now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    """The current India calendar month: [1st 00:00 IST, next 1st 00:00 IST)."""
    here = (now or _now()).astimezone(IST)
    start = here.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def _pct(part: int, whole: int) -> int:
    return round(100 * part / whole) if whole else 0


# --- each message's stage and trigger mode -----------------------------------------


async def message_meta(session, messages: Iterable[Messages]) -> dict:
    """{message id: (stage, trigger mode)} for a page; one read of its templates."""
    msgs = list(messages)
    ids = {m.template_id for m in msgs if m.template_id is not None}
    if not ids:
        return {}
    tpls = {tid: (stage, trig) for tid, stage, trig in (await session.execute(
        select(EmailTemplates.id, EmailTemplates.stage, EmailTemplates.trigger).where(EmailTemplates.id.in_(ids))
    )).all()}
    out = {}
    for m in msgs:
        found = tpls.get(m.template_id)
        if found is None:
            continue
        stage, trig = found
        mode = (trig or {}).get("mode") if isinstance(trig, dict) else None
        out[m.id] = (stage.value if stage is not None else None, mode or "MANUAL")
    return out


# --- the figures ----------------------------------------------------------------------


async def _email(session, where: list) -> dict:
    """messages, sends, sent, guests, delivered, bounced, failed, opened for the messages `where` picks."""
    msgs = (await session.execute(
        select(func.count(), func.coalesce(func.sum(Messages.recipients), 0), func.coalesce(func.sum(Messages.sent_count), 0))
        .select_from(Messages).join(Events, Events.id == Messages.event_id).where(Messages.kind != MessageKind.TEST, *where)
    )).one()
    D = MessageDeliveries
    bounced = D.outcome.in_((O.bounced, O.complained, O.undelivered))
    d = (await session.execute(
        select(
            func.count(func.distinct(func.coalesce(D.registration_id, D.request_id))),
            func.count().filter(D.outcome.in_((O.delivered, O.read))),
            func.count().filter(bounced),
            func.count().filter(or_(D.status.in_((S.failed, S.dead)), bounced)),
            func.count().filter(D.outcome == O.read),
        )
        .select_from(D).join(Messages, Messages.id == D.message_id).join(Events, Events.id == Messages.event_id)
        .where(Messages.kind != MessageKind.TEST, *where)
    )).one()
    return dict(messages=int(msgs[0]), sends=int(msgs[1]), sent=int(msgs[2]), guests=int(d[0]), delivered=int(d[1]),
                bounced=int(d[2]), failed=int(d[3]), opened=int(d[4]))


async def _app(session, where: list) -> tuple[int, int]:
    from app.api.notifications.models import NotificationStatus, Notifications as N

    row = (await session.execute(
        select(func.count(), func.count().filter(N.status == NotificationStatus.read))
        .select_from(N).join(Events, Events.id == N.event_id)
        .where(N.type.in_(APP_KINDS), N.is_deleted == False, *where)  # noqa: E712
    )).one()
    return int(row[0]), int(row[1])


async def _whatsapp_event(session, event_id: int) -> tuple[int, int]:
    from app.api.club_whatsapp.reach_models import ClubWhatsAppBroadcastRecipients as R, ClubWhatsAppBroadcasts as B

    row = (await session.execute(
        select(func.count().filter(R.status.in_(WA_REACHED)), func.count().filter(R.status == "read"))
        .select_from(R).join(B, B.id == R.broadcast_id).where(B.event_id == event_id)
    )).one()
    return int(row[0]), int(row[1])


async def _whatsapp_club(session, club_id: int, start: datetime, end: datetime) -> tuple[int, int]:
    from app.api.club_whatsapp.reach_models import ClubWhatsAppBroadcastRecipients as R

    row = (await session.execute(
        select(func.count().filter(R.status.in_(WA_REACHED)), func.count().filter(R.status == "read"))
        .where(R.club_id == club_id, R.sent_at.isnot(None), R.sent_at >= start, R.sent_at < end)
    )).one()
    return int(row[0]), int(row[1])


def _shape(email: dict, app: tuple[int, int], wa: tuple[int, int]) -> dict:
    known = email["delivered"] + email["bounced"]
    delivered_pct = _pct(email["delivered"], known) if known else _pct(email["sent"], email["sends"])
    reached = app[0] + wa[0]
    return dict(
        messages=email["messages"], sends=email["sends"], guests=email["guests"], delivered_pct=delivered_pct,
        read_pct=round(100 * (app[1] + wa[1]) / reached) if reached else None, failed=email["failed"],
        reads=dict(
            app=dict(reached=app[0], read=app[1]), whatsapp=dict(reached=wa[0], read=wa[1]),
            email=dict(delivered=email["delivered"], opened=email["opened"]),
        ),
    )


async def event_summary(session, event: Events) -> dict:
    """The event's totals over every message (F4.1 subtitle and panel)."""
    from app.api.notifications.models import Notifications as N

    email = await _email(session, [Messages.event_id == event.id])
    app = await _app(session, [N.event_id == event.id])
    wa = await _whatsapp_event(session, event.id)
    return _shape(email, app, wa)


async def club_month(session, club_id: Optional[int], now: Optional[datetime] = None) -> Optional[dict]:
    """The club's message figures for the current India calendar month (F4.1 "This month")."""
    if club_id is None:
        return None
    start, end = month_bounds(now)
    email = await _email(session, [Events.club_id == club_id, Events.is_deleted == False,  # noqa: E712
                                   Messages.created_at >= start, Messages.created_at < end])
    from app.api.notifications.models import Notifications as N

    app = await _app(session, [Events.club_id == club_id, Events.is_deleted == False,  # noqa: E712
                               N.created_at >= start, N.created_at < end])
    wa = await _whatsapp_club(session, club_id, start, end)
    return dict(month=start.strftime("%Y-%m"), starts_at=start, ends_at=end, **_shape(email, app, wa))


# --- after the event (F4.4) ------------------------------------------------------------


async def _thank_you(session, event: Events) -> Optional[Messages]:
    """The first send of the event's post-event journey email."""
    return await session.scalar(
        select(Messages).join(EmailTemplates, EmailTemplates.id == Messages.template_id)
        .where(Messages.event_id == event.id, Messages.kind != MessageKind.TEST, EmailTemplates.stage == EmailStage.POST_EVENT)
        .order_by(Messages.created_at, Messages.id).limit(1)
    )


async def _drafts(session, event: Events, limit: int = 50) -> tuple[list[dict], int]:
    """The event's own custom emails that were never sent: written, waiting for Send or their timer."""
    sent = select(Messages.id).where(Messages.template_id == EmailTemplates.id, Messages.kind != MessageKind.TEST).exists()
    where = and_(EmailTemplates.event_id == event.id, EmailTemplates.stage == EmailStage.CUSTOM, ~sent)
    total = int(await session.scalar(select(func.count()).select_from(EmailTemplates).where(where)) or 0)
    rows = (await session.scalars(
        select(EmailTemplates).where(where).order_by(EmailTemplates.updated_at.desc(), EmailTemplates.id).limit(limit)
    )).all()
    items = [
        dict(
            template_id=t.id, name=t.name, subject=t.subject, enabled=bool(t.enabled),
            trigger_mode=((t.trigger or {}).get("mode") if isinstance(t.trigger, dict) else None) or "MANUAL",
            due_at=t.due_at, updated_at=t.updated_at,
        )
        for t in rows
    ]
    return items, total


async def recommend(session, survey_id) -> tuple[int, Optional[dict]]:
    """(replies, recommend score) from the survey's answers, by the feedback
    page's own rule (live.service._results): the survey's first `nps`
    question; an answer counts when it is a whole number; 9-10 promote, 0-6
    detract; score = round(100 x (promoters - detractors) / answers), from
    -100 to +100; would_recommend_pct = round(100 x promoters / answers).
    None when the survey has no such question or nobody answered it."""
    from app.api.live.models import FeedbackResponses as F, FeedbackSurveys
    from app.api.live.service import _NPS_RE, _answer

    questions = await session.scalar(select(FeedbackSurveys.questions).where(FeedbackSurveys.id == survey_id))
    key = next((q.get("key") for q in (questions or []) if isinstance(q, dict) and q.get("kind") == "nps" and q.get("key")), None)
    if key is None:
        replies = await session.scalar(select(func.count()).select_from(F).where(F.survey_id == survey_id)) or 0
        return int(replies), None
    from sqlalchemy import Numeric, cast

    v = _answer(key)
    ok = v.op("~")(_NPS_RE)
    n = cast(v, Numeric)
    replies, total, pro, det = (int(x or 0) for x in (await session.execute(
        select(func.count(), func.count().filter(ok), func.count().filter(ok & (n >= 9)), func.count().filter(ok & (n <= 6)))
        .where(F.survey_id == survey_id)
    )).one())
    if not total:
        return replies, None
    return replies, dict(
        score=round(100 * (pro - det) / total), would_recommend_pct=round(100 * pro / total),
        passives_pct=round(100 * (total - pro - det) / total), detractors_pct=round(100 * det / total), answers=total,
    )


async def after_event(session, event: Events, now: Optional[datetime] = None) -> dict:
    from app.api.checkins.models import CheckIns
    from app.api.club_whatsapp.inbox_models import ALL, ClubWhatsAppOptOuts as OptOuts
    from app.api.live.models import FeedbackSurveys

    now = now or _now()
    thank_you = await _thank_you(session, event)
    survey = await session.scalar(select(FeedbackSurveys).where(FeedbackSurveys.event_id == event.id))
    ends = event.event_datetime + timedelta(hours=float(event.duration or 0)) if event.event_datetime else None
    # From the thank-you; else from when the survey went; else from the end.
    since = thank_you.created_at if thank_you is not None else (survey.sent_at if survey is not None and survey.sent_at else ends)
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=IST)
    if since is not None and since > now:
        since = None

    replies, score = (0, None) if survey is None else await recommend(session, survey.id)
    checked_in = int(await session.scalar(select(func.count()).select_from(CheckIns).where(CheckIns.event_id == event.id)) or 0)
    drafts, drafts_total = await _drafts(session, event)

    wa_stops = complaints = unsubscribes = 0
    if since is not None:
        # Batch 18: the unsubscribe link of this event's marketing-style emails (app/api/club_optouts).
        from app.api.club_optouts import service as optouts

        unsubscribes = await optouts.count_for_event(session, event.id, since)
        if event.club_id is not None:
            wa_stops = int(await session.scalar(
                select(func.count()).select_from(OptOuts).where(OptOuts.club_id == event.club_id, OptOuts.scope == ALL, OptOuts.at >= since)
            ) or 0)
        D = MessageDeliveries
        complaints = int(await session.scalar(
            select(func.count()).select_from(D).join(Messages, Messages.id == D.message_id)
            .where(Messages.event_id == event.id, Messages.kind != MessageKind.TEST, D.outcome == O.complained, D.outcome_at >= since)
        ) or 0)
    return dict(
        thank_you=dict(message_id=thank_you.id, sent_at=thank_you.created_at, recipients=thank_you.recipients) if thank_you is not None else None,
        checked_in=checked_in,
        drafts=drafts, drafts_total=drafts_total,
        replies=replies, recommend=score,
        unsubscribed=wa_stops + complaints + unsubscribes, unsubscribed_since=since,
        unsubscribed_by=dict(whatsapp=wa_stops, email_complaints=complaints, email=unsubscribes),
    )
