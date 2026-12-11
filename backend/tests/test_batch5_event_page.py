"""Batch 5: what the public website's event page and events list need
(docs/scale/BATCH5.md): city, Verified tag, "N from your college", FAQ,
venue address and notes, the organiser card, the list's pager."""
from datetime import datetime, timedelta, timezone

import pytest

from app.api.closeout.models import EventStatus
from app.core import cities
from tests.conftest import auth_header

API = "/api/v1/discover"


# ─── 1. City ─────────────────────────────────────────────────────────────


async def test_the_city_is_the_one_the_address_names_last_then_the_nearest(session):
    assert cities.of(location_name="Thuruthu Coworks, Panampilly Nagar, Kochi 682036")["slug"] == "kochi"
    assert cities.of(location_name="Govt College, Payyannur, Kannur 670309")["slug"] == "kannur"
    assert cities.of(location_name="Technopark Phase 3")["slug"] == "thiruvananthapuram"
    assert cities.of(location_name="Some hall", lat=12.93, lng=77.62)["slug"] == "bengaluru"
    assert cities.of(location_name="Somewhere", lat=1.0, lng=1.0) is None
    assert cities.of(location_name="Kochi", is_online=True) is None
    # Not part of a longer word.
    assert cities.of(location_name="Palakkadu Road") is None
    # The club's own city wins, by any name; one outside the list still shows, with no page.
    assert cities.of(city="Cochin", location_name="Bengaluru")["slug"] == "kochi"
    assert cities.of(city="Shillong") == {"slug": "shillong", "name": "Shillong", "state": None, "known": False}


@pytest.fixture
async def page_world(session, make_club, make_event):
    now = datetime.now(timezone.utc)
    owner, club = await make_club(name="B5 Circuit", email="b5-owner@example.com")
    e = await make_event(
        club=club, created_by=owner, name="B5 Hack Night", event_datetime=now + timedelta(days=5),
        location_name="Koramangala Hub, Bengaluru", lat=12.93, lng=77.62, lifecycle=EventStatus.published,
    )
    await session.commit()
    return dict(owner=owner, club=club, event=e, now=now)


async def test_the_event_page_and_its_card_carry_the_city(client, page_world):
    e = page_world["event"]
    r = await client.get(f"{API}/events/{e.slug}")
    assert r.status_code == 200, r.text
    assert r.json()["event"]["city"] == {"slug": "bengaluru", "name": "Bengaluru", "state": "Karnataka", "known": True}
    r = await client.get(f"{API}/events", params={"q": "B5 Hack"})
    card = next(i for i in r.json()["items"] if i["id"] == e.id)
    assert card["city"]["slug"] == "bengaluru"


# ─── 2. Verified tag ─────────────────────────────────────────────────────


async def test_an_admin_gives_and_takes_back_the_verified_tag_and_it_is_audited(client, session, page_world, make_admin, mint_token):
    from sqlalchemy import select

    from app.api.audit.models import AdminAuditLogs
    from app.api.users.models import AdminRoles

    club, e = page_world["club"], page_world["event"]
    content = await make_admin(email="b5-content@example.com", role=AdminRoles.content)
    viewer = await make_admin(email="b5-viewer@example.com", role=AdminRoles.viewer)
    await session.commit()
    h = auth_header(await mint_token(content))

    page = (await client.get(f"{API}/events/{e.slug}")).json()
    assert page["club"]["verified"] is False
    r = await client.put(f"/api/v1/admin/clubs/{club.id}/verified", json={"verified": True}, headers=auth_header(await mint_token(viewer)))
    assert r.status_code == 403
    r = await client.put(f"/api/v1/admin/clubs/{club.id}/verified", json={"verified": True, "note": "Checked the college letter"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["verified_badge"] is True and r.json()["verified_badge_at"]
    # Again: nothing more recorded.
    assert (await client.put(f"/api/v1/admin/clubs/{club.id}/verified", json={"verified": True}, headers=h)).status_code == 200
    page = (await client.get(f"{API}/events/{e.slug}")).json()
    assert page["club"]["verified"] is True
    assert (await client.get(f"{API}/clubs/{club.slug}")).json()["club"]["verified"] is True
    assert (await client.put(f"/api/v1/admin/clubs/{club.id}/verified", json={"verified": False}, headers=h)).json()["verified_badge"] is False
    actions = (await session.scalars(select(AdminAuditLogs.action).where(AdminAuditLogs.entity_id == str(club.id)))).all()
    assert sorted(a for a in actions if a.startswith("club.verified")) == ["club.verified_badge", "club.verified_badge_removed"]
    assert (await client.put("/api/v1/admin/clubs/999999/verified", json={"verified": True}, headers=h)).status_code == 404


# ─── 3. N from your college ──────────────────────────────────────────────


async def test_from_your_college_counts_confirmed_guests_of_the_readers_college_only_signed_in(
    client, session, page_world, make_user, make_registration, mint_token,
):
    from app.api.orgs.models import Organizations, OrgTypes
    from app.api.users.models import UserProfiles

    e = page_world["event"]
    cet, other = Organizations(name="CET", type=OrgTypes.college), Organizations(name="TKM", type=OrgTypes.college)
    session.add_all([cet, other])
    await session.flush()
    people = []
    for i, org in enumerate([cet, cet, cet, other, None]):
        u = await make_user(email=f"b5-col-{i}@example.com", username=f"b5col{i}")
        session.add(UserProfiles(user_id=u.id, full_name=f"P {i}", org_id=org.id if org else None))
        people.append(u)
    me = people[0]
    await session.flush()
    for u in people:
        await make_registration(event=e, user=u)
    # A revoked ticket does not count.
    revoked = await make_registration(event=e, user=await make_user(email="b5-col-r@example.com", username="b5colr"))
    session.add(UserProfiles(user_id=revoked.user_id, full_name="R", org_id=cet.id))
    revoked.ticket_revoked_at = datetime.now(timezone.utc)
    await session.commit()

    anon = await client.get(f"{API}/events/{e.slug}/viewer")
    assert anon.status_code == 200 and anon.json() == {"signed_in": False, "from_your_college": None, "following_club": None, "certificate_url": None}
    r = await client.get(f"{API}/events/{e.slug}/viewer", headers=auth_header(await mint_token(me)))
    assert r.status_code == 200, r.text
    assert r.json()["from_your_college"] == {"count": 2, "org_id": cet.id, "org_name": "CET"}
    assert r.json()["following_club"] is False
    # No college on the profile: nothing.
    r = await client.get(f"{API}/events/{e.slug}/viewer", headers=auth_header(await mint_token(people[4])))
    assert r.json()["from_your_college"] is None
    assert (await client.get(f"{API}/events/no-such-event/viewer")).status_code == 404


# ─── 4. FAQ ──────────────────────────────────────────────────────────────


async def test_the_club_saves_an_ordered_faq_and_the_public_reads_it(client, session, page_world, make_user, mint_token):
    e, owner = page_world["event"], page_world["owner"]
    stranger = await make_user(email="b5-faq-x@example.com", username="b5faqx")
    await session.commit()
    h = auth_header(await mint_token(owner))
    body = {"items": [
        {"question": "Is it free?", "answer": "Yes."},
        {"question": "  ", "answer": "dropped"},
        {"question": "Do I need a laptop?", "answer": "Bring one if you can."},
    ]}
    assert (await client.put(f"/api/v1/events/{e.id}/faq", json=body, headers=auth_header(await mint_token(stranger)))).status_code in (401, 403)
    r = await client.put(f"/api/v1/events/{e.id}/faq", json=body, headers=h)
    assert r.status_code == 200, r.text
    assert [i["question"] for i in r.json()["items"]] == ["Is it free?", "Do I need a laptop?"]
    # Reordered: the order sticks.
    r = await client.put(f"/api/v1/events/{e.id}/faq", json={"items": list(reversed([body["items"][0], body["items"][2]]))}, headers=h)
    assert [i["question"] for i in r.json()["items"]] == ["Do I need a laptop?", "Is it free?"]
    public = (await client.get(f"/api/v1/events/{e.id}/faq")).json()
    assert [i["question"] for i in public["items"]] == ["Do I need a laptop?", "Is it free?"]
    page = (await client.get(f"{API}/events/{e.slug}")).json()
    assert [i["answer"] for i in page["faq"]] == ["Bring one if you can.", "Yes."]
    too_many = {"items": [{"question": f"Q{i}", "answer": "A"} for i in range(31)]}
    assert (await client.put(f"/api/v1/events/{e.id}/faq", json=too_many, headers=h)).status_code == 422
    # Batch 6, A3: "Duplicate event" copies the FAQ, in order.
    dup = await client.post(f"/api/v1/events/{e.id}/duplicate", json={"name": "B5 FAQ Copy", "event_datetime": "2027-11-20T03:30:00Z"}, headers=h)
    assert dup.status_code in (200, 201), dup.text
    assert dup.json()["copied"]["faq"] == 2
    copy = (await client.get(f"/api/v1/events/{dup.json()['id']}/faq")).json()
    assert [i["question"] for i in copy["items"]] == ["Do I need a laptop?", "Is it free?"]


# ─── 5. Venue address and notes (and the typed city) ─────────────────────


async def test_the_venue_address_note_and_city_are_saved_shown_and_cleared(client, session, make_club, mint_token):
    from app.api.events.models import EventCategories

    owner, club = await make_club(name="B5 Venue Club", email="b5-venue@example.com")
    cat = EventCategories(name="B5 Venue")
    session.add(cat)
    await session.commit()
    h = auth_header(await mint_token(owner))
    form = {
        "name": "B5 Venue Night", "event_datetime": (datetime.now(timezone.utc) + timedelta(days=9)).isoformat(), "duration": "2",
        "has_fee": "false", "status": "published", "category_id": str(cat.id), "location_name": "Thuruthu Coworks",
    }
    made = await client.post("/api/v1/events/create", data={
        **form, "venue_address": "  12 MG Road,\n Panampilly Nagar ", "venue_notes": "Gate 2, lift to the 3rd floor", "city_name": "Ernakulam",
    }, headers=h)
    assert made.status_code in (200, 201), made.text
    event_id, slug = made.json()["id"], made.json()["slug"]
    assert made.json()["venue_address"] == "12 MG Road, Panampilly Nagar"
    info = (await client.get(f"/api/v1/events/info/{event_id}")).json()
    assert info["venue_notes"] == "Gate 2, lift to the 3rd floor" and info["city_name"] == "Ernakulam"
    assert info["city"]["slug"] == "kochi"
    page = (await client.get(f"{API}/events/{slug}")).json()["event"]
    assert page["venue_address"] == "12 MG Road, Panampilly Nagar" and page["venue_notes"].startswith("Gate 2")
    assert page["city"]["slug"] == "kochi"
    # Left out: kept. Named in clear_fields: emptied.
    r = await client.put(f"/api/v1/events/update/{event_id}", data={**form, "name": "B5 Venue Night 2"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["venue_address"] == "12 MG Road, Panampilly Nagar"
    r = await client.put(f"/api/v1/events/update/{event_id}", data={**form, "clear_fields": "venue_notes,city_name"}, headers=h)
    assert r.json()["venue_notes"] is None and r.json()["city_name"] is None
    page = (await client.get(f"{API}/events/{slug}")).json()["event"]
    assert page["city"] is None  # "Thuruthu Coworks" names no city and has no point


# ─── 6. Organiser card ───────────────────────────────────────────────────


async def test_the_organiser_card_counts_public_events_and_says_where_to_write(client, session, page_world, make_event):
    club, owner, now = page_world["club"], page_world["owner"], page_world["now"]
    for i in range(3):
        await make_event(club=club, created_by=owner, name=f"B5 Past {i}", event_datetime=now - timedelta(days=30 * (i + 1)), lifecycle=EventStatus.closed)
    await make_event(club=club, created_by=owner, name="B5 Draft", event_datetime=now + timedelta(days=9), lifecycle=EventStatus.draft)
    club.contact_email = "hello@b5circuit.example"
    await session.commit()
    c = (await client.get(f"{API}/events/{page_world['event'].slug}")).json()["club"]
    assert c["events_count"] == 4  # the coming one and three held; never the draft
    assert c["events_last_year"] == 3 and c["events_per_month"] == 0.2
    assert c["message"] == {"kind": "email", "address": "hello@b5circuit.example"}


# ─── 7. The events list's pager ──────────────────────────────────────────


async def test_the_list_numbers_its_pages_and_a_page_too_deep_is_refused(client, session, page_world, make_event):
    from app.api.discover import service

    club, owner, now = page_world["club"], page_world["owner"], page_world["now"]
    for i in range(4):
        await make_event(club=club, created_by=owner, name=f"B5 Pager {i}", event_datetime=now + timedelta(days=10 + i), lifecycle=EventStatus.published)
    await session.commit()
    first = (await client.get(f"{API}/events", params={"q": "B5 Pager", "limit": 2, "sort": "date"})).json()
    assert (first["total"], first["page"], first["pages"], first["pages_capped"], first["sort"]) == (4, 1, 2, False, "date")
    assert first["max_page"] == service.MAX_OFFSET // 2 + 1
    second = (await client.get(f"{API}/events", params={"q": "B5 Pager", "limit": 2, "sort": "date", "page": 2})).json()
    assert second["offset"] == 2 and second["page"] == 2
    assert [i["name"] for i in second["items"]] == ["B5 Pager 2", "B5 Pager 3"]
    # By cursor: no page number.
    by_cursor = (await client.get(f"{API}/events", params={"q": "B5 Pager", "limit": 2, "sort": "date", "after": first["next_cursor"]})).json()
    assert by_cursor["page"] is None and [i["name"] for i in by_cursor["items"]] == ["B5 Pager 2", "B5 Pager 3"]
    deep = await client.get(f"{API}/events", params={"limit": 2, "page": service.MAX_OFFSET // 2 + 2})
    assert deep.status_code == 422 and deep.json()["errors"]["max_page"] == service.MAX_OFFSET // 2 + 1
    assert service.pager(5000, True, 0, 24, by_cursor=False) == {"page": 1, "pages": 42, "pages_capped": True, "max_page": 42}


# ─── 10. Rescheduled ─────────────────────────────────────────────────────


async def test_a_published_event_moved_to_a_new_date_says_so_and_moving_back_clears_it(client, session, make_club, mint_token):
    from app.api.events.models import EventCategories

    owner, club = await make_club(name="B5 Move Club", email="b5-move@example.com")
    cat = EventCategories(name="B5 Move")
    session.add(cat)
    await session.commit()
    h = auth_header(await mint_token(owner))
    first = (datetime.now(timezone.utc) + timedelta(days=9)).replace(microsecond=0)
    form = {"name": "B5 Move Night", "event_datetime": first.isoformat(), "duration": "2", "has_fee": "false",
            "status": "published", "category_id": str(cat.id)}
    made = (await client.post("/api/v1/events/create", data=form, headers=h)).json()
    page = (await client.get(f"{API}/events/{made['slug']}")).json()["event"]
    assert page["rescheduled"] is None
    # A small correction is not a new date.
    await client.put(f"/api/v1/events/update/{made['id']}", data={**form, "event_datetime": (first + timedelta(minutes=2)).isoformat()}, headers=h)
    assert (await client.get(f"{API}/events/{made['slug']}")).json()["event"]["rescheduled"] is None
    for days in (3, 5):
        r = await client.put(f"/api/v1/events/update/{made['id']}", data={**form, "event_datetime": (first + timedelta(days=days)).isoformat()}, headers=h)
        assert r.status_code == 200, r.text
    moved = (await client.get(f"{API}/events/{made['slug']}")).json()["event"]["rescheduled"]
    # The first date it had (after the small correction), not the one before the last move.
    assert datetime.fromisoformat(moved["from"]) == first + timedelta(minutes=2) and moved["at"]
    info = (await client.get(f"/api/v1/events/info/{made['id']}")).json()
    assert datetime.fromisoformat(info["rescheduled_from"].replace("Z", "+00:00")) == first + timedelta(minutes=2)
    await client.put(f"/api/v1/events/update/{made['id']}", data=form, headers=h)
    assert (await client.get(f"{API}/events/{made['slug']}")).json()["event"]["rescheduled"] is None


async def test_confirmed_guests_are_mailed_once_per_move(client, session, make_club, make_user, make_registration, mint_token):
    """Batch 6, A2: a move enqueues one job per new date; the job sends through
    the event's mail queue to the confirmed guests, once (client_ref); a job
    overtaken by a later move sends nothing."""
    from sqlalchemy import func, select

    from app.api.emails.models import MessageDeliveries, Messages
    from app.api.events import reschedule_mail
    from app.api.events.models import EventCategories, Events
    from app.core import jobs

    owner, club = await make_club(name="B6 Move Club", email="b6-move@example.com")
    cat = EventCategories(name="B6 Move")
    session.add(cat)
    await session.commit()
    h = auth_header(await mint_token(owner))
    first = (datetime.now(timezone.utc) + timedelta(days=9)).replace(microsecond=0)
    form = {"name": "B6 Move Night", "event_datetime": first.isoformat(), "duration": "2", "has_fee": "false",
            "status": "published", "category_id": str(cat.id)}
    made = (await client.post("/api/v1/events/create", data=form, headers=h)).json()
    event = await session.get(Events, made["id"])
    for n in range(2):
        await make_registration(event=event, user=await make_user(email=f"b6-move-{n}@example.com", username=f"b6move{n}"))
    await session.commit()

    def queued():
        return session.scalars(select(jobs.Jobs).where(jobs.Jobs.name == reschedule_mail.JOB).order_by(jobs.Jobs.id))

    # A small correction: no mail.
    await client.put(f"/api/v1/events/update/{made['id']}", data={**form, "event_datetime": (first + timedelta(minutes=2)).isoformat()}, headers=h)
    assert (await queued()).all() == []
    moves = [first + timedelta(days=3), first + timedelta(days=5)]
    for at in moves:
        r = await client.put(f"/api/v1/events/update/{made['id']}", data={**form, "event_datetime": at.isoformat()}, headers=h)
        assert r.status_code == 200, r.text
    # The same date sent again is no new job (deduped).
    await client.put(f"/api/v1/events/update/{made['id']}", data={**form, "event_datetime": moves[1].isoformat()}, headers=h)
    rows = (await queued()).all()
    assert len(rows) == 2
    older, newer = (datetime.fromisoformat(r.payload["start"]) for r in rows)
    # A job run late, after a later move, sends nothing for its date.
    assert (await reschedule_mail.send(session, made["id"], older))["why"] == "moved_again"
    # The suite runs jobs inline after each commit: each move was mailed when it
    # happened, once (sending the newer again finds that message).
    again = await reschedule_mail.send(session, made["id"], newer)
    assert again["sent"] is True
    msgs = (await session.scalars(select(Messages).where(Messages.event_id == made["id"], Messages.subject.like("New date:%"))
                                  .order_by(Messages.created_at))).all()
    assert len(msgs) == 2 and str(msgs[-1].id) == again["message_id"]
    for m in msgs:
        n = await session.scalar(select(func.count()).select_from(MessageDeliveries).where(MessageDeliveries.message_id == m.id))
        assert n == 2
