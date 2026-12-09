"""Batch 9: "Certificate after feedback" -- a per-event club switch, off by
default. On, an issued certificate unlocks (open, download, verify, send) only
once its guest has sent the event's feedback; the app is told so on
/events/info and on its feedback form."""
from datetime import datetime, timezone

from sqlalchemy import select

from app.api.audit.models import AdminAuditLogs
from app.api.deliveries.models import Deliveries, DeliveryKind
from app.api.events.certificates import availability
from app.api.live.models import FeedbackResponses, FeedbackSurveys
from tests.test_batch8_app import API, past  # noqa: F401  (the fixture)


async def _setup(session, past):  # noqa: F811
    eid = past["event"].id
    survey = FeedbackSurveys(event_id=eid, auto_send=True, delay_minutes=0, questions=[
        {"key": "overall", "kind": "rating", "label": "Overall?"}, {"key": "said", "kind": "text", "label": "Anything else?"}])
    session.add(survey)
    await session.flush()
    now = datetime.now(timezone.utc)
    other = (await session.execute(select(FeedbackResponses.registration_id))).scalars().all()
    from app.api.events.models import EventRegistrationsLink as R

    regs = (await session.scalars(select(R).where(R.event_id == eid))).all()
    for r in regs:
        r.certificate_issued_at = now
    theirs = next(r for r in regs if r.id != past["mine"].id)
    # The other guest answered before the club turned the switch on.
    session.add(FeedbackResponses(survey_id=survey.id, registration_id=theirs.id, answers={"overall": 4}))
    await session.commit()
    assert other == []
    return theirs


async def test_off_by_default_and_nothing_changes(client, session, past):  # noqa: F811
    await _setup(session, past)
    body = (await client.get(f"{API}/events/info/{past['event'].id}", headers=past["h"])).json()
    assert body["certificate_after_feedback"] is False and body["certificate_waits_for_feedback"] is False
    assert body["has_certificate"] is True
    num = past["mine"].certificate_no
    assert (await client.get(f"{API}/verify/certificates/{num}")).json()["valid"] is True


async def test_on_a_certificate_unlocks_once_the_guest_sends_feedback(client, session, past):  # noqa: F811
    theirs = await _setup(session, past)
    eid = past["event"].id
    url = f"{API}/events/{eid}/certificates/settings"
    assert (await client.get(url, headers=past["owner_h"])).json() == {"after_feedback": False, "waiting_feedback": 0, "unlocked_at": None}
    assert (await client.put(url, json={"after_feedback": True}, headers=past["h"])).status_code in (401, 403, 404)
    r = await client.put(url, json={"after_feedback": True}, headers=past["owner_h"])
    assert r.status_code == 200, r.text
    # The other guest answered already: unlocked by the backfill. Mine waits.
    assert r.json() == {"after_feedback": True, "waiting_feedback": 1, "unlocked_at": None}
    assert await session.scalar(select(AdminAuditLogs.id).where(AdminAuditLogs.action == "club.event.certificate_after_feedback"))
    summary = (await client.get(f"{API}/events/{eid}/certificates/summary", headers=past["owner_h"])).json()
    assert summary["after_feedback"] is True and summary["waiting_feedback"] == 1

    info = (await client.get(f"{API}/events/info/{eid}", headers=past["h"])).json()
    assert info["certificate_after_feedback"] is True and info["has_certificate"] is False
    assert info["certificate_waits_for_feedback"] is True
    num = past["mine"].certificate_no
    assert (await client.get(f"{API}/verify/certificates/{num}")).json()["valid"] is False
    v = (await client.get(f"{API}/verify/certificates/{theirs.certificate_no}")).json()
    assert v["valid"] is True, v
    locked = await client.get(f"{API}/events/certificates/{past['mine'].ticket_id}/pdf", headers=past["h"])
    assert (locked.status_code, locked.json()["error_code"]) == (403, "CERTIFICATE_NEEDS_FEEDBACK")

    # The club sends certificates: mine is held back, theirs goes.
    sent = await client.post(f"{API}/events/{eid}/certificates/send", json={"only": "unsent"}, headers=past["owner_h"])
    assert sent.status_code == 200, sent.text
    rows = (await session.execute(select(Deliveries.registration_id).where(
        Deliveries.event_id == eid, Deliveries.kind == DeliveryKind.certificate))).scalars().all()
    assert theirs.id in rows and past["mine"].id not in rows

    form = (await client.get(f"{API}/events/{eid}/my-feedback", headers=past["h"])).json()
    assert form["certificate_after_feedback"] is True and form["certificate"] == {"issued": True, "unlocked": False}
    done = await client.post(f"{API}/events/{eid}/my-feedback", json={"answers": {"overall": 5}}, headers=past["h"])
    assert done.status_code == 200 and done.json()["certificate_unlocked"] is True, done.text
    assert (await client.get(f"{API}/verify/certificates/{num}")).json()["valid"] is True
    info = (await client.get(f"{API}/events/info/{eid}", headers=past["h"])).json()
    assert info["has_certificate"] is True and info["certificate_waits_for_feedback"] is False
    # Sent now, because the club had sent the others'.
    rows = (await session.execute(select(Deliveries.registration_id).where(
        Deliveries.event_id == eid, Deliveries.kind == DeliveryKind.certificate))).scalars().all()
    assert past["mine"].id in rows


async def test_the_rule_needs_the_event_loaded_or_given(session, past):  # noqa: F811
    from types import SimpleNamespace

    reg = SimpleNamespace(certificate_revoked_at=None, certificate_issued_at=datetime.now(timezone.utc), feedback_submitted_at=None)
    assert availability(reg, SimpleNamespace(certificate_after_feedback=True)).reason == "feedback_needed"
    assert availability(reg, SimpleNamespace(certificate_after_feedback=False)).available is True


async def test_written_answers_are_capped_at_300_and_the_form_says_so(client, session, past):  # noqa: F811
    """Batch 9 (Figma E17): 300 characters, told to the client, 422 above."""
    await _setup(session, past)
    eid = past["event"].id
    form = (await client.get(f"{API}/events/{eid}/my-feedback", headers=past["h"])).json()
    assert form["text_max_length"] == 300
    assert next(q for q in form["questions"] if q["kind"] == "text")["max_length"] == 300
    stored = await session.scalar(select(FeedbackSurveys.questions).where(FeedbackSurveys.event_id == eid))
    assert "max_length" not in next(q for q in stored if q["kind"] == "text")  # the stored survey is untouched
    long = await client.post(f"{API}/events/{eid}/my-feedback", json={"answers": {"overall": 5, "said": "x" * 301}}, headers=past["h"])
    assert (long.status_code, long.json()["error_code"]) == (422, "ANSWER_TOO_LONG") and "said" in long.json()["errors"]
    ok = await client.post(f"{API}/events/{eid}/my-feedback", json={"answers": {"overall": 5, "said": "y" * 300}}, headers=past["h"])
    assert ok.status_code == 200, ok.text
