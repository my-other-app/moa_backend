"""The followers page: each follower with what they did with the club, the segments, and the audience above the list."""
from datetime import datetime, timedelta, timezone

import pytest

from app.api.clubs.models import ClubUsersLink
from app.api.links.models import TrackingLinks
from tests.conftest import auth_header

NOW = datetime.now(timezone.utc)


@pytest.fixture
async def world(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Circuit Society", email="fol@example.com")
    past1 = await make_event(club=club, created_by=owner, name="Hack Night 02", event_datetime=NOW - timedelta(days=120), duration=3.0)
    past2 = await make_event(club=club, created_by=owner, name="Hack Night 03", event_datetime=NOW - timedelta(days=40), duration=3.0)
    ahead = await make_event(club=club, created_by=owner, name="Hack Night 04", event_datetime=NOW + timedelta(days=5), duration=3.0)
    link = TrackingLinks(club_id=club.id, name="Instagram bio", code="ig12345", utm_source="instagram", utm_medium="social", utm_campaign="bio")
    session.add(link)
    await session.flush()
    regular = await make_user(email="regular@example.com")
    regular.full_name = "Ananya Iyer"
    once = await make_user(email="once@example.com")
    once.full_name = "Rohan Patil"
    fresh = await make_user(email="fresh@example.com")
    fresh.full_name = "Sneha J"
    quiet = await make_user(email="quiet@example.com")
    quiet.full_name = "Old Timer"
    session.add_all([
        ClubUsersLink(club_id=club.id, user_id=regular.id, is_following=True, created_at=NOW - timedelta(days=200)),
        ClubUsersLink(club_id=club.id, user_id=once.id, is_following=True, created_at=NOW - timedelta(days=50), tracking_link_id=link.id),
        ClubUsersLink(club_id=club.id, user_id=fresh.id, is_following=True, created_at=NOW - timedelta(days=3)),
        ClubUsersLink(club_id=club.id, user_id=quiet.id, is_following=True, created_at=NOW - timedelta(days=300)),
    ])
    await make_registration(event=past1, user=regular, full_name="Ananya Iyer", is_attended=True)
    await make_registration(event=past2, user=regular, full_name="Ananya Iyer", is_attended=True)
    await make_registration(event=ahead, user=regular, full_name="Ananya Iyer")
    await make_registration(event=past2, user=once, full_name="Rohan Patil", is_attended=True)
    await make_registration(event=ahead, user=fresh, full_name="Sneha J")
    await session.commit()
    return {"h": auth_header(await mint_token(owner)), "club": club}


async def test_each_follower_carries_what_they_did_with_the_club(client, world):
    page = (await client.get("/api/v1/clubs/followers/list", headers=world["h"])).json()
    assert page["total"] == 4 and [r["user"]["full_name"] for r in page["items"]] == ["Sneha J", "Rohan Patil", "Ananya Iyer", "Old Timer"]  # newest first
    by = {r["user"]["full_name"]: r for r in page["items"]}
    a = by["Ananya Iyer"]
    assert a["registrations"] == 3 and a["attended"] == 2 and a["upcoming"] == 1 and "regulars" in a["segments"] and "new" not in a["segments"]
    assert by["Rohan Patil"]["source"] == "Instagram bio" and "once" in by["Rohan Patil"]["segments"]
    assert "new" in by["Sneha J"]["segments"] and "never" in by["Sneha J"]["segments"] and by["Sneha J"]["upcoming"] == 1
    assert "quiet" in by["Old Timer"]["segments"] and "never" in by["Old Timer"]["segments"]
    assert "quiet" not in by["Ananya Iyer"]["segments"]  # in for something ahead
    assert page["counts"] == {"all": 4, "new": 1, "regulars": 1, "once": 1, "never": 2, "quiet": 1}

    active = (await client.get("/api/v1/clubs/followers/list?sort=active", headers=world["h"])).json()["items"]
    assert [r["user"]["full_name"] for r in active][:2] == ["Ananya Iyer", "Rohan Patil"]
    regs = (await client.get("/api/v1/clubs/followers/list?segment=regulars", headers=world["h"])).json()
    assert regs["total"] == 1 and regs["items"][0]["user"]["full_name"] == "Ananya Iyer"
    found = (await client.get("/api/v1/clubs/followers/list?search=roh", headers=world["h"])).json()["items"]
    assert [r["user"]["full_name"] for r in found] == ["Rohan Patil"]
    assert (await client.get("/api/v1/clubs/followers/list?segment=vip", headers=world["h"])).status_code == 422


async def test_the_audience_above_the_list(client, world):
    i = (await client.get("/api/v1/clubs/followers/insights", headers=world["h"])).json()
    assert i["total"] == 4 and i["new"] == 1 and i["came"] == 2 and i["regulars"] == 1 and i["registered_ahead"] == 2 and i["quiet"] == 1
    assert i["next_event"]["name"] == "Hack Night 04"
    assert len(i["growth"]) == 12 and i["growth"][-1]["total"] == 4 and i["growth"][-1]["joined"] >= 1
    assert i["sources"][0]["name"] == "On the app" and {s["name"] for s in i["sources"]} == {"On the app", "Instagram bio"}
    assert i["by_org"][0] == {"name": "Not given", "count": 4}
    assert i["segments"]["all"] == 4

    csv = await client.get("/api/v1/clubs/followers/export.csv?segment=never", headers=world["h"])
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    lines = csv.text.lstrip("﻿").splitlines()
    assert lines[0].startswith("name,username,organisation") and len(lines) == 3


async def test_the_followers_export_as_a_workbook(client, world):
    import csv as csv_mod
    import io
    from datetime import date

    from tests.spreadsheet_helpers import assert_same_as_csv, records, workbook_of

    as_csv = await client.get("/api/v1/clubs/followers/export.csv", params={"segment": "never"}, headers=world["h"])
    head, *rows = list(csv_mod.reader(io.StringIO(as_csv.text.lstrip("\ufeff"))))
    r = await client.get("/api/v1/clubs/followers/export.csv", params={"segment": "never", "format": "xlsx"}, headers=world["h"])
    sheet = workbook_of(r, "followers-never.xlsx").active
    assert r.headers.get("cache-control") == as_csv.headers.get("cache-control")  # whatever the CSV gets
    assert [c.value for c in sheet[1]] == head and sheet.title == "Followers"
    assert_same_as_csv(sheet, as_csv.text)
    got = records(sheet)
    assert [g["name"] for g in got] == [row[0] for row in rows] and {g["name"] for g in got} == {"Sneha J", "Old Timer"}
    sneha = next(g for g in got if g["name"] == "Sneha J")
    # The day a date, the counts numbers, as the CSV writes them.
    assert sneha["followed_on"].date() == date.fromisoformat(next(row for row in rows if row[0] == "Sneha J")[3])
    assert (sneha["registrations"], sneha["came"]) == (1, 0)
    assert (await client.get("/api/v1/clubs/followers/export.csv", params={"format": "ods"}, headers=world["h"])).status_code == 422
    assert (await client.get("/api/v1/clubs/followers/export.csv", params={"segment": "vip", "format": "xlsx"}, headers=world["h"])).status_code == 422


async def test_followers_page_in_sql_keyset_and_offset(client, session, world, make_user):
    """Pages come from SQL: `next_after` walks every follower once with no
    repeats, offset pages hold exactly `limit` rows, and search/name sort
    and the segment counts are worked out in the database."""
    club = world["club"]
    for i in range(7):
        u = await make_user(email=f"bulk{i}@example.com")
        u.full_name = f"Bulk {i}"
        session.add(ClubUsersLink(club_id=club.id, user_id=u.id, is_following=True, created_at=NOW - timedelta(days=10 + i)))
    await session.commit()
    url = "/api/v1/clubs/followers/list"

    seen, after, pages = [], None, 0
    while True:
        params = {"limit": 3} | ({"after": after} if after else {})
        page = (await client.get(url, params=params, headers=world["h"])).json()
        assert len(page["items"]) <= 3 and page["limit"] == 3 and page["total"] == 11
        seen += [r["user"]["full_name"] for r in page["items"]]
        pages += 1
        after = page["next_after"]
        if not after:
            break
    assert pages == 4 and len(seen) == 11 and len(set(seen)) == 11
    assert seen[0] == "Sneha J" and seen[-1] == "Old Timer"  # newest → oldest

    oldest = (await client.get(url, params={"sort": "oldest", "limit": 2}, headers=world["h"])).json()
    nxt = (await client.get(url, params={"sort": "oldest", "limit": 2, "after": oldest["next_after"]}, headers=world["h"])).json()
    assert [r["user"]["full_name"] for r in oldest["items"] + nxt["items"]][:2] == ["Old Timer", "Ananya Iyer"]
    # A cursor of one order is refused by the other.
    assert (await client.get(url, params={"sort": "newest", "after": oldest["next_after"]}, headers=world["h"])).status_code == 422

    off = (await client.get(url, params={"sort": "name", "limit": 4, "offset": 4}, headers=world["h"])).json()
    names = [r["user"]["full_name"] for r in off["items"]]
    assert len(names) == 4 and names == sorted(names, key=str.lower) and off["next_after"] is None

    found = (await client.get(url, params={"search": "bulk", "limit": 5}, headers=world["h"])).json()
    assert found["total"] == 7 and len(found["items"]) == 5
    assert (await client.get(url, params={"search": "100%"}, headers=world["h"])).json()["total"] == 0  # % is literal
    never = (await client.get(url, params={"segment": "never", "limit": 100}, headers=world["h"])).json()
    assert never["total"] == 9 == never["counts"]["never"] and len(never["items"]) == 9


async def test_followers_insights_are_aggregates(client, session, world):
    from app.api.interests.models import InterestCategory, Interests
    from app.api.users.models import UserInterests

    cat = InterestCategory(name="Arts")
    session.add(cat)
    await session.flush()
    music = Interests(name="Music", category_id=cat.id)
    session.add(music)
    await session.flush()
    from sqlalchemy import select

    uids = (await session.scalars(select(ClubUsersLink.user_id).where(ClubUsersLink.club_id == world["club"].id).order_by(ClubUsersLink.id))).all()
    for uid in uids[:2]:
        session.add(UserInterests(user_id=uid, interest_id=music.id))
    await session.commit()
    i = (await client.get("/api/v1/clubs/followers/insights", headers=world["h"])).json()
    assert i["interests"] == [{"name": "Music", "count": 2}]
    assert sum(g["joined"] for g in i["growth"]) + (i["growth"][0]["total"] - i["growth"][0]["joined"]) == 4
