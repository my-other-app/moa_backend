"""The app's Following feed (batch 5, item 9): posts and events of followed
clubs merged by when each was made (an event: first published, batch 6), one
keyset cursor over both."""
from datetime import datetime, timedelta, timezone

from app.api.closeout.models import EventStatus
from app.api.threads.models import ClubThreads
from tests.conftest import auth_header


async def test_posts_and_events_merge_by_time_and_page_by_one_cursor(client, session, make_club, make_event, make_user, mint_token):
    fan = await make_user(email="ff-fan@example.com", username="fffan")
    clubs = []
    for i in range(3):
        owner, c = await make_club(name=f"FF Club {i}", email=f"ff-{i}@example.com")
        clubs.append((owner, c))
    await session.commit()
    h = auth_header(await mint_token(fan))
    for _, c in clubs[:2]:  # follows two of the three
        assert (await client.post(f"/api/v1/clubs/follow/{c.id}", headers=h)).status_code == 200
    base = datetime.now(timezone.utc) - timedelta(days=1)
    want = []
    for n in range(12):
        owner, c = clubs[n % 3]
        at = base + timedelta(minutes=n)
        if n % 2:
            row = ClubThreads(club_id=c.id, body=f"Post {n}", kind="post", created_at=at)
            session.add(row)
            await session.flush()
            key = ("post", str(row.id))
        else:
            row = await make_event(club=c, created_by=owner, name=f"FF Event {n}", event_datetime=base + timedelta(days=5),
                                   lifecycle=EventStatus.published)
            row.created_at = row.published_at = at
            key = ("event", row.id)
        if n % 3 != 2:
            want.append((at, key))
    # Same moment as a post: the event comes first.
    owner, c = clubs[0]
    tie = base + timedelta(minutes=30)
    tie_post = ClubThreads(club_id=c.id, body="Tie post", kind="post", created_at=tie)
    session.add(tie_post)
    tie_event = await make_event(club=c, created_by=owner, name="FF Tie", event_datetime=base + timedelta(days=5), lifecycle=EventStatus.published)
    tie_event.created_at = tie_event.published_at = tie
    # Never: a draft, a deleted post, a hidden event.
    draft = await make_event(club=c, created_by=owner, name="FF Draft", event_datetime=base + timedelta(days=5), lifecycle=EventStatus.draft)
    draft.created_at = tie
    session.add(ClubThreads(club_id=c.id, body="Gone", kind="post", created_at=tie, is_deleted=True))
    await session.flush()
    want.append((tie, ("event", tie_event.id)))
    want.append((tie, ("post", str(tie_post.id))))
    await session.commit()
    want = [k for _, k in sorted(want, key=lambda w: (-w[0].timestamp(), w[1][0], w[1][1] if w[1][0] == "event" else w[1][1]))]

    got, after = [], None
    while True:
        params = {"limit": 3} | ({"after": after} if after else {})
        r = await client.get("/api/v1/threads/feed/following", params=params, headers=h)
        assert r.status_code == 200, r.text
        page = r.json()
        for item in page["items"]:
            got.append((item["kind"], item["post"]["id"] if item["kind"] == "post" else item["event"]["id"]))
        after = page["next_cursor"]
        if not after:
            break
    assert got == want
    assert got[0] == ("event", tie_event.id) and got[1] == ("post", str(tie_post.id))
    assert (await client.get("/api/v1/threads/feed/following", params={"after": "garbage"}, headers=h)).status_code == 422
    assert (await client.get("/api/v1/threads/feed/following")).status_code in (401, 403)


async def test_a_draft_published_today_is_new_today(client, session, make_club, make_event, make_user, mint_token):
    """events.published_at (batch 6, A1): stamped by the database on the first
    write out of draft, never moved after; the feed and sort=newest read it."""
    from sqlalchemy import select, text

    from app.api.events.models import Events

    fan = await make_user(email="pub-fan@example.com", username="pubfan")
    owner, c = await make_club(name="Pub Club", email="pub-club@example.com")
    await session.commit()
    h = auth_header(await mint_token(fan))
    assert (await client.post(f"/api/v1/clubs/follow/{c.id}", headers=h)).status_code == 200
    long_ago = datetime.now(timezone.utc) - timedelta(days=30)
    old = await make_event(club=c, created_by=owner, name="Pub Old", event_datetime=long_ago + timedelta(days=60), lifecycle=EventStatus.published)
    draft = await make_event(club=c, created_by=owner, name="Pub Draft", event_datetime=long_ago + timedelta(days=60), lifecycle=EventStatus.draft)
    await session.flush()
    await session.execute(text("UPDATE events SET created_at = :a, published_at = :a WHERE id = :i"), {"a": long_ago + timedelta(days=1), "i": old.id})
    await session.execute(text("UPDATE events SET created_at = :a WHERE id = :i"), {"a": long_ago, "i": draft.id})
    await session.commit()
    assert (await session.scalar(select(Events.published_at).where(Events.id == draft.id))) is None
    await session.execute(text("UPDATE events SET status = 'published' WHERE id = :i"), {"i": draft.id})
    await session.commit()
    first = await session.scalar(select(Events.published_at).where(Events.id == draft.id))
    assert first is not None and first > long_ago + timedelta(days=29)
    # Moving on (published → live) keeps the first publish time.
    await session.execute(text("UPDATE events SET status = 'live' WHERE id = :i"), {"i": draft.id})
    await session.commit()
    assert await session.scalar(select(Events.published_at).where(Events.id == draft.id)) == first
    await session.execute(text("UPDATE events SET status = 'published' WHERE id = :i"), {"i": draft.id})
    await session.commit()

    page = (await client.get("/api/v1/threads/feed/following", headers=h)).json()
    assert [i["event"]["id"] for i in page["items"]] == [draft.id, old.id]
    assert page["items"][0]["created_at"] == page["items"][0]["event"]["published_at"]
    newest = (await client.get("/api/v1/discover/events", params={"sort": "newest", "limit": 50})).json()
    ids = [e["id"] for e in newest["items"] if e["id"] in (draft.id, old.id)]
    assert ids == [draft.id, old.id]
