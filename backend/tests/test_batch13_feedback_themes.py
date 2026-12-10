"""Batch 13 item 3 (club F1.4): a theme on each written survey answer, by a
keyword grouper (live/feedback_themes.py): labelled as it is saved, the
answers from before by the sweep's backlog."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.api.live import feedback_themes as ft
from app.api.live import service
from app.api.live.models import FeedbackResponses, FeedbackSurveys

NOW = datetime.now(timezone.utc)
QUESTIONS = [{"key": "overall", "kind": "rating", "label": "Overall"},
             {"key": "change", "kind": "text", "label": "What should we change?"}]


def test_the_grouper(session):
    assert ft.label("The schedule got delayed and the keynote started late") == "Schedule"
    assert ft.label("Long queue at the registration desk, waited 40 min") == "Queues"
    assert ft.label("Lunch ran out, more snacks please") == "Food & breaks"
    assert ft.label("Loved it, thanks!") == "Praise"
    assert ft.label("asdf") == "Other"
    assert ft.label("   ") is None
    assert ft.themes_for(QUESTIONS, {"overall": 5, "change": "Mic was too low"}) == {"change": "Sound & screen"}


async def _survey(session, make_club, make_event, make_user, make_registration, n):
    owner, club = await make_club(name="Theme Club", email="theme-club@example.com")
    event = await make_event(club=club, created_by=owner, name="Theme Night", event_datetime=NOW - timedelta(days=1))
    survey = FeedbackSurveys(event_id=event.id, auto_send=False, delay_minutes=0, questions=QUESTIONS, sent_at=NOW)
    session.add(survey)
    await session.flush()
    regs = [await make_registration(event=event, user=await make_user(email=f"theme-{i}@example.com")) for i in range(n)]
    return event, survey, regs


async def test_saved_answers_get_a_theme_and_the_results_group_them(session, make_club, make_event, make_user, make_registration):
    event, _, regs = await _survey(session, make_club, make_event, make_user, make_registration, 3)
    await session.commit()
    for reg, text in zip(regs, ("Start on time please", "The talks overran the schedule", "Food was cold")):
        await service.save_answers(session, event, reg, {"overall": 4, "change": text})
    rows = list((await session.scalars(select(FeedbackResponses))).all())
    assert all(r.themes_at is not None for r in rows)
    assert sorted(r.themes["change"] for r in rows) == ["Food & breaks", "Schedule", "Schedule"]

    results = (await service.feedback_for_club(session, event))["results"]
    assert results["themes"] == [{"key": "change", "label": "What should we change?",
                                  "themes": [{"label": "Schedule", "count": 2}, {"label": "Food & breaks", "count": 1}]}]
    texts = await service.feedback_texts(session, event, "change")
    assert {i["text"]: i["theme"] for i in texts["items"]}["Food was cold"] == "Food & breaks"


async def test_the_backlog_labels_answers_from_before(session, make_club, make_event, make_user, make_registration):
    _, survey, regs = await _survey(session, make_club, make_event, make_user, make_registration, 2)
    session.add(FeedbackResponses(survey_id=survey.id, registration_id=regs[0].id, answers={"change": "Wifi kept dropping"}))
    session.add(FeedbackResponses(survey_id=survey.id, registration_id=regs[1].id, answers={"overall": 5}))
    await session.commit()
    assert await ft.label_backlog(session) == 2
    rows = {r.registration_id: r for r in (await session.scalars(select(FeedbackResponses))).all()}
    assert rows[regs[0].id].themes == {"change": "Venue"}
    assert rows[regs[1].id].themes == {} and rows[regs[1].id].themes_at is not None
    assert await ft.label_backlog(session) == 0
