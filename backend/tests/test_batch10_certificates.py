"""Batch 10 item 2: "Certificate after feedback" lifts by itself when the
survey closes (certificates.feedback_lock): audited, the waiting guests'
certificates mailed when the club already sent the event's."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.api.audit.models import AdminAuditLogs
from app.api.certificates import feedback_lock
from app.api.deliveries.models import Deliveries, DeliveryKind
from app.api.events.models import Events
from app.api.live.models import FeedbackSurveys
from tests.test_batch8_app import API, past  # noqa: F401  (the fixture)
from tests.test_batch9_certificates import _setup


async def _locked(client, session, past, *, sent_days_ago: float):  # noqa: F811
    theirs = await _setup(session, past)
    eid = past["event"].id
    survey = await session.scalar(select(FeedbackSurveys).where(FeedbackSurveys.event_id == eid))
    survey.sent_at = datetime.now(timezone.utc) - timedelta(days=sent_days_ago)
    await session.commit()
    r = await client.put(f"{API}/events/{eid}/certificates/settings", json={"after_feedback": True}, headers=past["owner_h"])
    assert r.status_code == 200 and r.json()["waiting_feedback"] == 1, r.text
    return theirs, survey


async def _deliveries(session, eid):
    return (await session.execute(select(Deliveries.registration_id).where(
        Deliveries.event_id == eid, Deliveries.kind == DeliveryKind.certificate))).scalars().all()


async def test_the_window_rule(session):
    event = Events(event_datetime=datetime(2026, 12, 1, 10, tzinfo=timezone.utc), duration=2.0)
    assert feedback_lock.survey_closes_at(event, None) == datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    sent = datetime(2026, 12, 2, tzinfo=timezone.utc)
    survey = FeedbackSurveys(sent_at=sent, due_at=datetime(2026, 12, 1, 13, tzinfo=timezone.utc))
    assert feedback_lock.survey_closes_at(event, survey) == sent + timedelta(days=7)
    survey.sent_at = None
    assert feedback_lock.survey_closes_at(event, survey) == datetime(2026, 12, 8, 13, tzinfo=timezone.utc)


async def test_still_open_nothing_lifts(client, session, past):  # noqa: F811
    await _locked(client, session, past, sent_days_ago=2)
    assert await feedback_lock.sweep(session, datetime.now(timezone.utc)) == 0
    await session.refresh(past["event"])
    assert past["event"].certificate_unlocked_at is None


async def test_closed_survey_lifts_the_lock_audits_and_mails_if_sent(client, session, past):  # noqa: F811
    theirs, _survey = await _locked(client, session, past, sent_days_ago=8)
    eid = past["event"].id
    # The club sent certificates already: theirs went, mine was held back.
    assert (await client.post(f"{API}/events/{eid}/certificates/send", json={"only": "unsent"},
                              headers=past["owner_h"])).status_code == 200
    assert past["mine"].id not in await _deliveries(session, eid)

    assert await feedback_lock.sweep(session, datetime.now(timezone.utc)) == 1
    event = await session.scalar(select(Events).where(Events.id == eid).execution_options(populate_existing=True))
    assert event.certificate_unlocked_at is not None
    audit = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "club.event.certificate_unlocked"))
    assert audit is not None and audit.actor_id is None and audit.entity_id == str(eid)
    assert audit.details["waiting"] == 1 and audit.details["mailed"] is True and audit.details["reason"] == "survey_closed"
    # Mine is queued now, once; theirs is not sent twice.
    rows = await _deliveries(session, eid)
    assert past["mine"].id in rows and rows.count(theirs.id) == rows.count(past["mine"].id)

    # Open everywhere; the form and the settings say so.
    num = past["mine"].certificate_no
    assert (await client.get(f"{API}/verify/certificates/{num}")).json()["valid"] is True
    info = (await client.get(f"{API}/events/info/{eid}", headers=past["h"])).json()
    assert info["has_certificate"] is True and info["certificate_waits_for_feedback"] is False
    assert info["certificate_unlocked_at"]
    form = (await client.get(f"{API}/events/{eid}/my-feedback", headers=past["h"])).json()
    assert form["certificate_after_feedback"] is False and form["certificate"]["unlocked"] is True
    settings = (await client.get(f"{API}/events/{eid}/certificates/settings", headers=past["owner_h"])).json()
    assert settings["after_feedback"] is True and settings["waiting_feedback"] == 0 and settings["unlocked_at"]
    # Swept again: nothing more.
    assert await feedback_lock.sweep(session, datetime.now(timezone.utc)) == 0

    # Switched off and on again: the lock is back until the sweep sees the closed survey.
    url = f"{API}/events/{eid}/certificates/settings"
    await client.put(url, json={"after_feedback": False}, headers=past["owner_h"])
    again = (await client.put(url, json={"after_feedback": True}, headers=past["owner_h"])).json()
    assert again["unlocked_at"] is None and again["waiting_feedback"] == 1
    assert await feedback_lock.sweep(session, datetime.now(timezone.utc)) == 1


async def test_not_sent_by_the_club_means_no_mail(client, session, past):  # noqa: F811
    await _locked(client, session, past, sent_days_ago=10)
    eid = past["event"].id
    assert await feedback_lock.sweep(session, datetime.now(timezone.utc)) == 1
    assert await _deliveries(session, eid) == []
    audit = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "club.event.certificate_unlocked"))
    assert audit.details["mailed"] is False
    # Open for the guest now (the file itself needs wkhtmltopdf, so the rule is read directly).
    from app.api.events.certificates import availability
    from app.api.events.models import EventRegistrationsLink

    reg = await session.scalar(select(EventRegistrationsLink).where(EventRegistrationsLink.id == past["mine"].id)
                               .execution_options(populate_existing=True))
    event = await session.scalar(select(Events).where(Events.id == eid).execution_options(populate_existing=True))
    assert availability(reg, event).available is True
