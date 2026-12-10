"""The live room: the quiz the host drives, the floor's questions, polls, the
feedback survey after, and the updates pushed to phones."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.api.checkins.models import CheckInVia, CheckIns
from app.api.live import service
from app.config import settings
from app.core import after_commit
from tests.conftest import auth_header

START = datetime.now(timezone.utc) + timedelta(hours=1)
KEY_A = "browser-aaaaaaaa"
KEY_B = "browser-bbbbbbbb"


@pytest.fixture
async def world(client, session, make_club, make_event, make_user, make_registration, mint_token, monkeypatch):
    from app.core.rate_limit import limiter

    monkeypatch.setattr(limiter, "enabled", False)
    owner, club = await make_club(name="Circuit Society", email="live@example.com")
    event = await make_event(club=club, created_by=owner, name="Hack Night 04", event_datetime=START, duration=3.0, location_name="Lab 3")
    a = await make_user(email="sneha-l@example.com")
    b = await make_user(email="rohan-l@example.com")
    c = await make_user(email="anon-l@example.com")
    r_a = await make_registration(event=event, user=a, full_name="Sneha J")
    r_b = await make_registration(event=event, user=b, full_name="Rohan P")
    await make_registration(event=event, user=c, full_name="Not Here")
    session.add(CheckIns(event_id=event.id, registration_id=r_a.id, via=CheckInVia.gate, checked_in_at=START, door_label="Gate A"))
    session.add(CheckIns(event_id=event.id, registration_id=r_b.id, via=CheckInVia.gate, checked_in_at=START, door_label="Gate A"))
    await session.commit()
    other_owner, _other = await make_club(name="Other", email="other-live@example.com")
    return {"event": event, "club": club, "owner": owner, "a": r_a, "b": r_b, "h": auth_header(await mint_token(owner)), "other": auth_header(await mint_token(other_owner)), "a_user": a}


def _u(world, path=""):
    return f"/api/v1/events/{world['event'].id}/live{path}"


def _q(prompt, correct="a", seconds=20):
    return {"prompt": prompt, "options": [{"key": "a", "label": "512 KB"}, {"key": "b", "label": "8 MB"}, {"key": "c", "label": "64 KB"}], "correct_key": correct, "seconds": seconds}


# --- quiz ----------------------------------------------------------------------


async def test_the_host_runs_the_quiz_and_the_room_plays_it_by_code(client, session, world):
    h = world["h"]
    quiz = await client.get(_u(world, "/quiz"), headers=h)
    assert quiz.status_code == 200 and quiz.json()["status"] == "draft" and quiz.json()["questions"] == []
    assert (await client.post(_u(world, "/quiz/host/start"), headers=h)).status_code == 422  # nothing to ask yet

    q1 = await client.post(_u(world, "/quiz/questions"), json=_q("RAM on an ESP32-S3?"), headers=h)
    assert q1.status_code == 201, q1.text
    q2 = await client.post(_u(world, "/quiz/questions"), json=_q("int8 saves mainly…", correct="b", seconds=10), headers=h)
    assert q2.status_code == 201
    bad = await client.post(_u(world, "/quiz/questions"), json={**_q("x"), "correct_key": "z"}, headers=h)
    assert bad.status_code == 422
    assert (await client.get(_u(world, "/quiz"), headers=world["other"])).status_code in (403, 404)

    started = await client.post(_u(world, "/quiz/host/start"), headers=h)
    assert started.status_code == 200, started.text
    code = started.json()["join_code"]
    assert len(code) == 6 and started.json()["status"] == "live" and started.json()["current_index"] == -1

    assert (await client.post("/api/v1/live/quiz/join", json={"code": "000000", "name": "Nobody"})).status_code == 404
    join_a = await client.post("/api/v1/live/quiz/join", json={"code": code, "name": "  Sneha   J "})
    assert join_a.status_code == 201, join_a.text
    assert join_a.json()["name"] == "Sneha J" and join_a.json()["event_id"] == world["event"].id
    pa = {"X-Live-Player": join_a.json()["player_key"]}
    join_b = await client.post("/api/v1/live/quiz/join", json={"code": code, "name": "Rohan"})
    pb = {"X-Live-Player": join_b.json()["player_key"]}
    assert (await client.get(_u(world, "/quiz/play"), headers={"X-Live-Player": "nope"})).status_code == 401

    lobby = await client.get(_u(world, "/quiz/play"), headers=pa)
    assert lobby.json()["status"] == "live" and lobby.json()["question"] is None and lobby.json()["total"] == 2
    assert (await client.post(_u(world, "/quiz/answer"), json={"option_key": "a"}, headers=pa)).status_code == 409

    nxt = await client.post(_u(world, "/quiz/host/next"), headers=h)
    assert nxt.json()["current_index"] == 0 and nxt.json()["players"] == 2 and nxt.json()["question"]["correct_key"] == "a"
    play = await client.get(_u(world, "/quiz/play"), headers=pa)
    assert play.json()["question"]["prompt"] == "RAM on an ESP32-S3?" and play.json()["question"]["correct_key"] is None  # not revealed yet
    assert "correct_key" not in play.json()["question"]["options"][0]

    # While answers are open, an answer is taken and nothing more is said: not
    # whether it was right, not its points, not the score with them.
    right = await client.post(_u(world, "/quiz/answer"), json={"option_key": "a"}, headers=pa)
    assert right.status_code == 200, right.text
    assert right.json() == {"correct": None, "points": None, "score": 0, "answered": True}
    assert (await client.post(_u(world, "/quiz/answer"), json={"option_key": "b"}, headers=pa)).status_code == 409  # once
    wrong = await client.post(_u(world, "/quiz/answer"), json={"option_key": "c"}, headers=pb)
    assert wrong.json() == {"correct": None, "points": None, "score": 0, "answered": True}
    assert (await client.post(_u(world, "/quiz/answer"), json={"option_key": "q"}, headers=pb)).status_code == 422

    host = await client.get(_u(world, "/quiz/host"), headers=h)
    tally = host.json()["question"]
    assert tally["answered"] == 2 and [c["count"] for c in tally["counts"]] == [1, 0, 1]
    assert host.json()["leaderboard"][0]["name"] == "Sneha J" and host.json()["leaderboard"][1]["score"] == 0

    # Answered, the player's own state gives nothing away either: the answer
    # they gave, and no right answer, points, verdict, rank or board.
    mine = (await client.get(_u(world, "/quiz/play"), headers=pa)).json()
    assert mine["question"]["my_answer"] == "a" and mine["question"]["correct_key"] is None
    assert mine["question"]["my_points"] is None and mine["question"]["my_correct"] is None
    assert mine["score"] == 0 and mine["rank"] is None and mine["leaderboard"] == []

    # The clock runs out: a late answer is refused and the right answer shows for everyone.
    quiz_row = await service.quiz_of(session, world["event"])
    quiz_row.question_opened_at = datetime.now(timezone.utc) - timedelta(seconds=40)
    await session.commit()
    late = await client.post("/api/v1/live/quiz/join", json={"code": code, "name": "Late"})
    assert (await client.post(_u(world, "/quiz/answer"), json={"option_key": "a"}, headers={"X-Live-Player": late.json()["player_key"]})).status_code == 409
    assert (await client.get(_u(world, "/quiz/play"), headers={"X-Live-Player": late.json()["player_key"]})).json()["question"]["correct_key"] == "a"
    told = (await client.get(_u(world, "/quiz/play"), headers=pa)).json()
    q = told["question"]
    assert q["correct_key"] == "a" and q["my_answer"] == "a" and q["my_correct"] is True and 900 <= q["my_points"] <= 1000
    assert told["score"] == q["my_points"] and told["rank"] == 1 and told["leaderboard"][0] == {"rank": 1, "name": "Sneha J", "score": q["my_points"]}
    theirs = (await client.get(_u(world, "/quiz/play"), headers=pb)).json()["question"]
    assert (theirs["my_answer"], theirs["my_correct"], theirs["my_points"]) == ("c", False, 0)

    assert (await client.post(_u(world, "/quiz/host/next"), headers=h)).json()["current_index"] == 1
    ended = await client.post(_u(world, "/quiz/host/next"), headers=h)  # past the last question
    assert ended.json()["status"] == "ended" and ended.json()["join_code"] is None
    final = await client.get(_u(world, "/quiz/play"), headers=pa)
    assert final.json()["status"] == "ended" and final.json()["leaderboard"][0] == {"rank": 1, "name": "Sneha J", "score": q["my_points"]}

    # Hosting again starts clean.
    again = await client.post(_u(world, "/quiz/host/start"), headers=h)
    assert again.json()["players"] == 0 and again.json()["join_code"] != code
    assert (await client.get(_u(world, "/quiz/play"), headers=pa)).status_code == 401


# --- Q&A ----------------------------------------------------------------------


async def test_questions_wait_for_the_organiser_then_the_room_votes_them_up(client, world):
    h = world["h"]
    assert (await client.post(_u(world, "/questions"), json={"text": "Is there a power bank station?"})).status_code == 422  # no browser key
    asked = await client.post(_u(world, "/questions"), json={"text": "Is there a power bank station? My laptop is at 12%", "author_name": "Sneha J."}, headers={"X-Live-Key": KEY_A})
    assert asked.status_code == 201, asked.text
    assert asked.json()["status"] == "pending" and asked.json()["mine"] is True
    spam = await client.post(_u(world, "/questions"), json={"text": "buy cheap followers at ..."}, headers={"X-Live-Key": KEY_B})
    tracks = await client.post(_u(world, "/questions"), json={"text": "Can teams switch tracks halfway?"}, headers={"X-Live-Key": KEY_B})

    board = await client.get(_u(world, "/questions"), headers=h)
    assert board.json()["approve_first"] is True and len(board.json()["to_review"]) == 3 and board.json()["board"] == []
    # The room sees nothing yet.
    feed = await client.get(_u(world), headers={"X-Live-Key": KEY_B})
    assert feed.json()["questions"] == [] and feed.json()["qa"] == {"approve_first": True, "open": True}

    assert (await client.post(_u(world, f"/questions/{asked.json()['id']}"), json={"action": "approve"}, headers=h)).json()["status"] == "approved"
    assert (await client.post(_u(world, f"/questions/{spam.json()['id']}"), json={"action": "reject"}, headers=h)).json()["status"] == "rejected"
    assert (await client.post(_u(world, f"/questions/{tracks.json()['id']}"), json={"action": "approve"}, headers=h)).status_code == 200

    v1 = await client.post(_u(world, f"/questions/{asked.json()['id']}/vote"), headers={"X-Live-Key": KEY_B})
    assert v1.json()["votes"] == 1 and v1.json()["voted"] is True
    v2 = await client.post(_u(world, f"/questions/{asked.json()['id']}/vote"), headers={"X-Live-Key": KEY_B})
    assert v2.json()["votes"] == 0 and v2.json()["voted"] is False  # taken back
    await client.post(_u(world, f"/questions/{asked.json()['id']}/vote"), headers={"X-Live-Key": KEY_B})
    await client.post(_u(world, f"/questions/{asked.json()['id']}/vote"), headers={"X-Live-Key": KEY_A})

    feed = await client.get(_u(world), headers={"X-Live-Key": KEY_B})
    qs = feed.json()["questions"]
    assert [q["text"][:8] for q in qs] == ["Is there", "Can team"] and qs[0]["votes"] == 2 and qs[0]["voted"] is True and qs[1]["voted"] is False
    assert qs[1]["mine"] is True and qs[0]["mine"] is False

    pinned = await client.post(_u(world, f"/questions/{tracks.json()['id']}"), json={"action": "pin"}, headers=h)
    assert pinned.json()["pinned"] is True
    pinned2 = await client.post(_u(world, f"/questions/{asked.json()['id']}"), json={"action": "pin"}, headers=h)
    assert pinned2.json()["pinned"] is True
    screen = await client.get(_u(world, "/screen"), headers=h)
    assert screen.json()["pinned"]["id"] == asked.json()["id"] and [b["id"] for b in screen.json()["board"]] == [tracks.json()["id"]]  # one pin at a time

    done = await client.post(_u(world, f"/questions/{asked.json()['id']}"), json={"action": "answered"}, headers=h)
    assert done.json()["status"] == "answered" and done.json()["pinned"] is False and done.json()["answered_at"]
    board = await client.get(_u(world, "/questions"), headers=h)
    assert len(board.json()["answered"]) == 1 and len(board.json()["board"]) == 1 and board.json()["rejected"] == 1
    assert (await client.post(_u(world, f"/questions/{asked.json()['id']}"), json={"action": "reopen"}, headers=h)).json()["status"] == "approved"

    # Switch approval off: a new question goes straight to the board.
    off = await client.patch(_u(world, "/questions/settings"), json={"approve_first": False}, headers=h)
    assert off.json()["approve_first"] is False
    direct = await client.post(_u(world, "/questions"), json={"text": "Will boards be available to take home?"}, headers={"X-Live-Key": KEY_A})
    assert direct.json()["status"] == "approved"
    assert (await client.post(_u(world, f"/questions/{uuid.uuid4()}"), json={"action": "approve"}, headers=h)).status_code == 404


# --- polls ----------------------------------------------------------------------


async def test_one_poll_runs_at_a_time_and_each_kind_counts_its_own_way(client, world):
    h = world["h"]
    words = await client.post(_u(world, "/polls"), json={"kind": "words", "prompt": "What are you building tonight?"}, headers=h)
    assert words.status_code == 201 and words.json()["status"] == "draft" and words.json()["results"] == {"responses": 0, "words": []}
    choice = await client.post(_u(world, "/polls"), json={"kind": "choice", "prompt": "How comfortable are you with embedded C?", "options": ["Never touched it", "A little", "Comfortable", "I dream in pointers"]}, headers=h)
    assert choice.status_code == 201
    assert (await client.post(_u(world, "/polls"), json={"kind": "choice", "prompt": "One answer?", "options": ["only"]}, headers=h)).status_code == 422
    rating = await client.post(_u(world, "/polls"), json={"kind": "rating", "prompt": "Rate the keynote"}, headers=h)
    assert rating.json()["results"]["rating"]["average"] is None

    assert (await client.post(_u(world, f"/polls/{words.json()['id']}/respond"), json={"value": "wake word"}, headers={"X-Live-Key": KEY_A})).status_code == 409  # not launched
    live = await client.post(_u(world, f"/polls/{words.json()['id']}/status"), json={"status": "live"}, headers=h)
    assert live.json()["status"] == "live" and live.json()["launched_at"]
    feed = await client.get(_u(world), headers={"X-Live-Key": KEY_A})
    assert feed.json()["poll"]["id"] == words.json()["id"] and feed.json()["poll"]["my_response"] is None

    r = await client.post(_u(world, f"/polls/{words.json()['id']}/respond"), json={"value": "  Wake  Word "}, headers={"X-Live-Key": KEY_A})
    assert r.status_code == 200 and r.json()["my_response"] == "wake word"
    await client.post(_u(world, f"/polls/{words.json()['id']}/respond"), json={"value": "wake word"}, headers={"X-Live-Key": KEY_B})
    changed = await client.post(_u(world, f"/polls/{words.json()['id']}/respond"), json={"value": "gesture control"}, headers={"X-Live-Key": KEY_B})
    assert changed.json()["results"] == {"responses": 2, "words": [{"word": "wake word", "count": 1}, {"word": "gesture control", "count": 1}]}

    # Launching the choice poll closes the word cloud.
    live2 = await client.post(_u(world, f"/polls/{choice.json()['id']}/status"), json={"status": "live"}, headers=h)
    assert live2.json()["status"] == "live"
    polls = await client.get(_u(world, "/polls"), headers=h)
    by = {p["id"]: p for p in polls.json()}
    assert by[words.json()["id"]]["status"] == "closed" and by[words.json()["id"]]["closed_at"]
    assert (await client.post(_u(world, f"/polls/{words.json()['id']}/respond"), json={"value": "late"}, headers={"X-Live-Key": KEY_A})).status_code == 409
    assert (await client.patch(_u(world, f"/polls/{words.json()['id']}"), json={"options": ["x", "y"]}, headers=h)).status_code == 409

    assert (await client.post(_u(world, f"/polls/{choice.json()['id']}/respond"), json={"value": "Something else"}, headers={"X-Live-Key": KEY_A})).status_code == 422
    await client.post(_u(world, f"/polls/{choice.json()['id']}/respond"), json={"value": "A little"}, headers={"X-Live-Key": KEY_A})
    res = await client.post(_u(world, f"/polls/{choice.json()['id']}/respond"), json={"value": "A little"}, headers={"X-Live-Key": KEY_B})
    assert res.json()["results"]["choices"][1] == {"label": "A little", "count": 2, "pct": 100}

    closed = await client.post(_u(world, f"/polls/{choice.json()['id']}/status"), json={"status": "closed"}, headers=h)
    assert closed.json()["status"] == "closed"
    assert (await client.get(_u(world), headers={"X-Live-Key": KEY_A})).json()["poll"] is None

    await client.post(_u(world, f"/polls/{rating.json()['id']}/status"), json={"status": "live"}, headers=h)
    assert (await client.post(_u(world, f"/polls/{rating.json()['id']}/respond"), json={"value": "7"}, headers={"X-Live-Key": KEY_A})).status_code == 422
    await client.post(_u(world, f"/polls/{rating.json()['id']}/respond"), json={"value": "5"}, headers={"X-Live-Key": KEY_A})
    r5 = await client.post(_u(world, f"/polls/{rating.json()['id']}/respond"), json={"value": "4"}, headers={"X-Live-Key": KEY_B})
    assert r5.json()["results"]["rating"]["average"] == 4.5 and r5.json()["results"]["rating"]["histogram"][4] == {"value": 5, "count": 1, "pct": 50}

    assert (await client.delete(_u(world, f"/polls/{rating.json()['id']}"), headers=h)).status_code == 200
    assert len((await client.get(_u(world, "/polls"), headers=h)).json()) == 2


# --- feedback ----------------------------------------------------------------------


async def test_the_survey_goes_to_whoever_was_there_and_each_link_is_theirs(client, session, world, monkeypatch):
    h = world["h"]
    sent = []
    monkeypatch.setattr(service.email_mod, "send_email", lambda **kw: sent.append(kw))

    fb = await client.get(_u(world, "/feedback"), headers=h)
    assert fb.status_code == 200, fb.text
    assert fb.json()["auto_send"] is True and fb.json()["delay_minutes"] == 60 and [q["kind"] for q in fb.json()["questions"]] == ["rating", "rating", "nps", "text"]
    assert fb.json()["sends_at"] and fb.json()["results"]["responses"] == 0 and fb.json()["checked_in"] == 2 and fb.json()["previous"] is None

    put = await client.put(_u(world, "/feedback"), json={"delay_minutes": 30, "questions": [{"key": "overall", "kind": "rating", "label": "How was it?"}, {"key": "recommend", "kind": "nps", "label": "Recommend us?"}, {"key": "change", "kind": "text", "label": "What should change?"}]}, headers=h)
    assert put.status_code == 200 and put.json()["delay_minutes"] == 30 and len(put.json()["questions"]) == 3
    assert (await client.put(_u(world, "/feedback"), json={"questions": []}, headers=h)).status_code == 422

    # Not due yet: the event has not even started.
    assert await service.sweep(session) == 0

    go = await client.post(_u(world, "/feedback/send"), headers=h)
    assert go.status_code == 200, go.text
    assert go.json()["sent"] == 2 and go.json()["invited"] == 2 and go.json()["sent_at"]
    await after_commit.drain()  # the mails go after the commit, off the request
    assert {m["recipients"][0] for m in sent} == {"sneha-l@example.com", "rohan-l@example.com"}
    link = next(line for line in sent[0]["text"].splitlines() if line.startswith("http"))
    assert link.startswith(f"{settings.PUBLIC_SITE_URL}/feedback/{world['event'].id}/")
    path, _, token = link.partition("?k=")
    reg_id = path.rsplit("/", 1)[1]

    assert (await client.get(f"/api/v1/events/{world['event'].id}/feedback/{reg_id}?k=wrong")).status_code == 404
    form = await client.get(f"/api/v1/events/{world['event'].id}/feedback/{reg_id}?k={token}")
    assert form.status_code == 200 and form.json()["submitted"] is False and form.json()["event_name"] == "Hack Night 04"
    assert (await client.post(f"/api/v1/events/{world['event'].id}/feedback/{reg_id}?k={token}", json={"answers": {}})).status_code == 422
    ok = await client.post(f"/api/v1/events/{world['event'].id}/feedback/{reg_id}?k={token}", json={"answers": {"overall": 5, "recommend": 10, "change": " More time for hacking, less for talks. "}})
    assert ok.status_code == 200
    assert (await client.get(f"/api/v1/events/{world['event'].id}/feedback/{reg_id}?k={token}")).json()["submitted"] is True

    other_link = next(line for line in sent[1]["text"].splitlines() if line.startswith("http"))
    other_path, _, other_token = other_link.partition("?k=")
    other_reg = other_path.rsplit("/", 1)[1]
    await client.post(f"/api/v1/events/{world['event'].id}/feedback/{other_reg}?k={other_token}", json={"answers": {"overall": 4, "recommend": 6}})

    fb = await client.get(_u(world, "/feedback"), headers=h)
    r = fb.json()["results"]
    assert r["responses"] == 2 and r["invited"] == 2
    assert r["nps"] == {"score": 0, "promoters": 50, "passives": 0, "detractors": 50, "count": 2}
    assert r["averages"] == [{"key": "overall", "label": "How was it?", "average": 4.5, "count": 2}]
    assert r["texts"] == ["More time for hacking, less for talks."]
    assert fb.json()["sends_at"] is None  # already sent


async def test_the_survey_sends_itself_after_the_event_and_last_time_shows_beside_it(client, session, world, make_event, monkeypatch):
    sent = []
    monkeypatch.setattr(service.email_mod, "send_email", lambda **kw: sent.append(kw))
    h = world["h"]
    past = await make_event(club=world["club"], created_by=world["owner"], name="Hack Night 03", event_datetime=START - timedelta(days=30), duration=3.0)
    # Last time's survey with a reply.
    past_survey = await service.survey_of(session, past)
    past_survey.sent_at = START - timedelta(days=29)
    session.add(service.FeedbackResponses(survey_id=past_survey.id, registration_id=world["a"].id, answers={"overall": 4, "recommend": 9, "change": "Fans next time?"}))
    await session.commit()

    fb = await client.get(_u(world, "/feedback"), headers=h)
    assert fb.json()["previous"]["event_name"] == "Hack Night 03" and fb.json()["previous"]["nps"]["score"] == 100 and fb.json()["previous"]["texts"] == ["Fans next time?"]

    ends = START + timedelta(hours=3)
    assert await service.sweep(session, now=ends + timedelta(minutes=59)) == 0
    assert await service.sweep(session, now=ends + timedelta(minutes=61)) == 1
    await after_commit.drain()
    assert len(sent) == 2
    assert await service.sweep(session, now=ends + timedelta(minutes=62)) == 0  # once

    # Switched off, nothing goes out by itself.
    late = await make_event(club=world["club"], created_by=world["owner"], name="Quiet one", event_datetime=START - timedelta(days=2), duration=1.0)
    await client.put(f"/api/v1/events/{late.id}/live/feedback", json={"auto_send": False}, headers=h)
    assert await service.sweep(session, now=START + timedelta(days=1)) == 0


# --- updates and the schedule ----------------------------------------------------------------------


async def test_an_update_reaches_the_room_and_shifting_a_block_sends_one(client, session, world, monkeypatch):
    h = world["h"]
    pushed = []

    async def fake_push(session_, user_ids, title, body, data=None, image_url=None):
        pushed.append({"user_ids": sorted(user_ids), "title": title, "body": body, "data": data})
        return len(user_ids)

    import app.core.notifications.service as push_mod

    monkeypatch.setattr(push_mod, "send_notification_to_users", fake_push)

    page = await client.get(_u(world, "/updates"), headers=h)
    body = page.json()
    assert body["audience"] == {"registered": 3, "checked_in": 2, "not_checked_in": 1} and body["items"] == []  # batch 13 added not_checked_in

    sent = await client.post(_u(world, "/updates"), json={"kind": "general", "text": "Doors are open — collect your board at the front desk", "audience": "registered"}, headers=h)
    assert sent.status_code == 201, sent.text
    assert sent.json()["recipients"] == 3 and sent.json()["pushed"] == 3
    assert pushed[0]["title"] == "Hack Night 04" and pushed[0]["data"]["type"] == "event_live_update" and len(pushed[0]["user_ids"]) == 3
    wifi = await client.post(_u(world, "/updates"), json={"kind": "general", "text": "Wi-Fi: CS-HackNight · password edge2026", "audience": "checked_in"}, headers=h)
    assert wifi.json()["recipients"] == 2
    assert (await client.post(_u(world, "/updates"), json={"text": "x"}, headers=h)).status_code == 422

    # In-app notifications were written too, one per guest.
    from sqlalchemy import select

    from app.api.notifications.models import Notifications

    notes = list((await session.scalars(select(Notifications).where(Notifications.event_id == world["event"].id))).all())
    assert len(notes) == 5 and {n.type for n in notes} == {"event_live_update"}
    assert any(n.description.startswith("Doors are open") and n.user_id == world["a_user"].id for n in notes)

    feed = await client.get(_u(world))
    assert feed.json()["banner"]["text"].startswith("Wi-Fi") and len(feed.json()["updates"]) == 2

    # A run of show to shift.
    a_url = f"/api/v1/events/{world['event'].id}/agenda"
    k = await client.post(a_url, json={"starts_at": (START).isoformat(), "ends_at": (START + timedelta(minutes=30)).isoformat(), "title": "Keynote"}, headers=h)
    hk = await client.post(a_url, json={"starts_at": (START + timedelta(minutes=30)).isoformat(), "ends_at": (START + timedelta(minutes=105)).isoformat(), "title": "Hack time"}, headers=h)
    dm = await client.post(a_url, json={"starts_at": (START + timedelta(minutes=150)).isoformat(), "title": "Demos"}, headers=h)
    assert k.status_code == 201 and hk.status_code == 201 and dm.status_code == 201

    shifted = await client.post(_u(world, "/schedule/shift"), json={"item_id": hk.json()["id"], "minutes": 10}, headers=h)
    assert shifted.status_code == 200, shifted.text
    assert shifted.json()["update"]["kind"] == "schedule" and "Hack time now starts at" in shifted.json()["update"]["text"] and "+10 min" in shifted.json()["update"]["text"]
    assert shifted.json()["update"]["recipients"] == 2  # checked-in only
    items = {i["title"]: i for i in shifted.json()["items"]}
    assert datetime.fromisoformat(items["Keynote"]["starts_at"]) == START
    assert datetime.fromisoformat(items["Hack time"]["starts_at"]) == START + timedelta(minutes=40)
    assert datetime.fromisoformat(items["Hack time"]["ends_at"]) == START + timedelta(minutes=115)
    assert datetime.fromisoformat(items["Demos"]["starts_at"]) == START + timedelta(minutes=160)
    assert (await client.post(_u(world, "/schedule/shift"), json={"item_id": str(uuid.uuid4()), "minutes": 10}, headers=h)).status_code == 404
    assert (await client.post(_u(world, "/schedule/shift"), json={"item_id": hk.json()["id"], "minutes": 0}, headers=h)).status_code == 422

    screen = await client.get(_u(world, "/screen"), headers=h)
    assert screen.json()["update"]["kind"] == "schedule" and screen.json()["quiz"] is None and screen.json()["poll"] is None
    assert (await client.get(_u(world, "/updates"), headers=world["other"])).status_code in (403, 404)


async def test_a_survey_that_fails_to_go_holds_up_none_after_it(client, session, world, make_event, monkeypatch, fail_once):
    from app.api.live.models import FeedbackSurveys

    monkeypatch.setattr(service.email_mod, "send_email", lambda **kw: None)
    # Due an hour after it ends, before the world's event's survey.
    earlier = await make_event(club=world["club"], created_by=world["owner"], name="Hack Night 03", event_datetime=START - timedelta(hours=2), duration=1.0)
    earlier_id, event_id = earlier.id, world["event"].id
    await service.survey_of(session, earlier)
    await service.survey_of(session, world["event"])
    now = START + timedelta(hours=5)

    async def sent_at(eid):
        return await session.scalar(select(FeedbackSurveys.sent_at).where(FeedbackSurveys.event_id == eid))

    failed = fail_once(service, "send_survey")
    assert await service.sweep(session, now=now) == 1
    assert len(failed) == 1
    assert await sent_at(earlier_id) is None and await sent_at(event_id) is not None
    # Next minute, the one that failed goes.
    assert await service.sweep(session, now=now) == 1
    assert await sent_at(earlier_id) is not None
    assert await service.sweep(session, now=now) == 0
    await after_commit.drain()


async def test_feedback_results_are_sql_aggregates_and_texts_page(client, session, world, make_user, make_registration):
    """Averages and NPS skip answers that aren't numbers; the card shows the
    latest 12 texts; /feedback/texts pages every one of them, newest first."""
    h = world["h"]
    survey = await service.survey_of(session, world["event"])
    survey.questions = [
        {"key": "overall", "kind": "rating", "label": "How was it?"},
        {"key": "recommend", "kind": "nps", "label": "Recommend us?"},
        {"key": "change", "kind": "text", "label": "What should change?"},
    ]
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(15):
        reg = await make_registration(event=world["event"], user=await make_user(email=f"fb{i}@example.com"))
        answers = {"overall": "great" if i == 0 else 3 + (i % 3), "recommend": 10 if i % 2 else "n/a", "change": f"note {i}" if i != 7 else ""}
        session.add(service.FeedbackResponses(survey_id=survey.id, registration_id=reg.id, answers=answers, submitted_at=base + timedelta(minutes=i)))
    await session.commit()

    r = (await client.get(_u(world, "/feedback"), headers=h)).json()["results"]
    assert r["responses"] == 15
    nums = [3 + (i % 3) for i in range(1, 15)]
    assert r["averages"] == [{"key": "overall", "label": "How was it?", "average": round(sum(nums) / 14, 1), "count": 14}]
    assert r["nps"]["count"] == 7 and r["nps"]["score"] == 100
    shown = [f"note {i}" for i in range(14, 1, -1) if i != 7][:12][::-1]
    assert r["texts"] == shown

    texts = (await client.get(_u(world, "/feedback/texts"), params={"key": "change", "limit": 5, "offset": 10}, headers=h)).json()
    assert texts["total"] == 14 and [t["text"] for t in texts["items"]] == ["note 3", "note 2", "note 1", "note 0"]
    assert (await client.get(_u(world, "/feedback/texts"), params={"key": "overall"}, headers=h)).status_code == 404


async def test_the_qa_board_caps_each_list_and_counts_in_sql(client, session, world):
    from app.api.live.models import LiveQuestions, QuestionStatus

    ev = world["event"].id
    for i in range(6):
        session.add(LiveQuestions(event_id=ev, text=f"board {i}", author_key=f"k{i}", status=QuestionStatus.approved, votes=i))
    for i in range(3):
        session.add(LiveQuestions(event_id=ev, text=f"wait {i}", author_key=f"w{i}", status=QuestionStatus.pending))
    session.add(LiveQuestions(event_id=ev, text="no", author_key="r", status=QuestionStatus.rejected))
    await session.commit()

    whole = (await client.get(_u(world, "/questions"), headers=world["h"])).json()
    assert len(whole["board"]) == 6 and len(whole["to_review"]) == 3 and whole["rejected"] == 1
    capped = (await client.get(_u(world, "/questions"), params={"limit": 2}, headers=world["h"])).json()
    assert [q["text"] for q in capped["board"]] == ["board 5", "board 4"]  # most votes first
    assert len(capped["to_review"]) == 2
    assert capped["counts"] == {"to_review": 3, "board": 6, "answered": 0, "rejected": 1}


async def test_choice_questions_quotes_club_reviews_and_export(client, session, world):
    """Batch 3: choice questions counted per option; quotes carry the name and
    session; a club shows chosen reviews on its page; results as CSV / XLSX."""
    from app.api.agenda.models import AgendaItems

    h, event = world["h"], world["event"]
    talk = AgendaItems(event_id=event.id, starts_at=START, title="Keynote")
    session.add(talk)
    await session.commit()
    questions = [
        {"key": "overall", "kind": "rating", "label": "How was it?"},
        {"key": "track", "kind": "choice", "label": "Best track?", "options": ["Web", "AI", "Cloud"]},
        {"key": "liked", "kind": "choice", "label": "What did you like?", "options": ["Food", "Talks", "Swag"], "multiple": True},
        {"key": "keynote", "kind": "text", "label": "The keynote?", "session_id": str(talk.id)},
    ]
    bad = await client.put(_u(world, "/feedback"), json={"questions": [{"key": "x", "kind": "choice", "label": "One?", "options": ["only"]}]}, headers=h)
    assert bad.status_code == 422
    stray = [dict(questions[3], session_id="00000000-0000-0000-0000-000000000001")]
    assert (await client.put(_u(world, "/feedback"), json={"questions": stray}, headers=h)).status_code == 422
    assert (await client.put(_u(world, "/feedback"), json={"questions": questions}, headers=h)).status_code == 200

    # Batch 8: anonymous unless the guest ticks "show my name" (a does, b does not).
    for reg, answers, show in ((world["a"], {"overall": 5, "track": "AI", "liked": ["Food", "Talks", "Nope"], "keynote": "Loved it"}, True),
                               (world["b"], {"overall": 4, "track": "Nope", "liked": ["Talks"], "keynote": "Too long"}, False)):
        token = service._survey_token(reg.id)
        r = await client.post(f"/api/v1/events/{event.id}/feedback/{reg.id}?k={token}", json={"answers": answers, "show_name": show})
        assert r.status_code == 200, r.text

    res = (await client.get(_u(world, "/feedback"), headers=h)).json()["results"]
    by = {c["key"]: c for c in res["choices"]}
    assert by["track"]["options"] == [{"option": "Web", "count": 0}, {"option": "AI", "count": 1}, {"option": "Cloud", "count": 0}]
    assert by["track"]["answered"] == 1  # "Nope" is not an option: dropped
    assert {o["option"]: o["count"] for o in by["liked"]["options"]} == {"Food": 1, "Talks": 2, "Swag": 0} and by["liked"]["answered"] == 2
    quote = next(q for q in res["quotes"] if q["text"] == "Loved it")
    assert quote["name"] == "Sneha J." and quote["name_shown"] is True and quote["session"] == {"id": str(talk.id), "title": "Keynote"}
    texts = (await client.get(_u(world, "/feedback/texts"), params={"key": "keynote"}, headers=h)).json()["items"]
    assert {t["text"]: t["name"] for t in texts} == {"Loved it": "Sneha J.", "Too long": None}
    assert "Rohan" not in str(res) and "Rohan" not in str(texts)

    show = await client.put(_u(world, f"/feedback/responses/{quote['response_id']}/show"), json={"show": True}, headers=h)
    assert show.status_code == 200 and show.json()["key"] == "keynote"
    assert (await client.put(_u(world, f"/feedback/responses/{quote['response_id']}/show"), json={"show": True}, headers=world["other"])).status_code in (403, 404)
    page = (await client.get(f"/api/v1/clubs/{world['club'].id}/reviews")).json()
    assert [(i["quote"], i["name"], i["rating"]) for i in page["items"]] == [("Loved it", "Sneha J.", 5)]
    assert page["items"][0]["session"]["title"] == "Keynote" and page["next_before"] is None
    await client.put(_u(world, f"/feedback/responses/{quote['response_id']}/show"), json={"show": False}, headers=h)
    assert (await client.get(f"/api/v1/clubs/{world['club'].id}/reviews")).json()["items"] == []

    csv = await client.get(_u(world, "/feedback/export.csv"), headers=h)
    assert csv.status_code == 200 and "text/csv" in csv.headers["content-type"]
    lines = csv.content.decode("utf-8-sig").splitlines()
    assert lines[0].startswith("Submitted at,Name (if shared),How was it?,Best track?,What did you like?,The keynote? (Keynote)")
    assert any("Food; Talks" in ln and "Sneha J." in ln for ln in lines[1:]) and len(lines) == 3
    assert "Rohan" not in csv.text and "@" not in csv.text
    xlsx = await client.get(_u(world, "/feedback/export.csv"), params={"format": "xlsx"}, headers=h)
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
