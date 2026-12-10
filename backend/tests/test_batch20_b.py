"""Batch 20 group B (docs/scale/BATCH20.md): the admin redesign's last
fields, the alert kinds' emitters, and the schedule shift's exemption from
the daily update push limit."""
from datetime import timedelta

from app.config import settings
from tests.test_batch13_update_channels import NOW, _base, world  # noqa: F401  (fixture)


async def test_a_schedule_shift_goes_past_the_push_limit_and_uses_none_of_it(client, session, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "LIVE_UPDATE_PUSHES_PER_DAY", 1)
    base, h = _base(world), world["h"]
    a_url = f"/api/v1/events/{world['event'].id}/agenda"
    item = await client.post(a_url, json={"starts_at": (NOW + timedelta(hours=1)).isoformat(), "title": "Keynote"}, headers=h)
    assert item.status_code == 201, item.text
    shift = f"/api/v1/events/{world['event'].id}/live/schedule/shift"

    # Before any update: the shift's notice is not counted.
    r = await client.post(shift, json={"item_id": item.json()["id"], "minutes": 10}, headers=h)
    assert r.status_code == 200, r.text
    assert (await client.get(base, headers=h)).json()["pushes_left_today"] == 1

    # The one update of the day, then a typed one is refused but a shift still goes.
    assert (await client.post(base, json={"kind": "general", "text": "Doors open", "audience": "registered"}, headers=h)).status_code == 201
    refused = await client.post(base, json={"kind": "schedule", "text": "Typed schedule note", "audience": "registered"}, headers=h)
    assert refused.status_code == 429 and refused.json()["error_code"] == "PUSH_LIMIT_REACHED"
    again = await client.post(shift, json={"item_id": item.json()["id"], "minutes": 5}, headers=h)
    assert again.status_code == 200, again.text
    assert "now starts at" in again.json()["update"]["text"]
    page = (await client.get(base, headers=h)).json()
    assert page["pushes_left_today"] == 0 and page["pushes_limit"] == 1


# ─── Organisations (OR1 / OR2) ───────────────────────────────────────────


async def test_organisations_carry_region_added_by_blocked_at_and_sort(client, session, make_admin, make_club, make_event, mint_token):
    from datetime import datetime, timezone

    from app.api.orgs.models import Organizations, OrgTypes
    from app.api.orgs.service import term_bounds
    from app.api.subscriptions.models import ClubSubscriptions, Plans, SubscriptionStatus
    from app.api.users.models import AdminRoles
    from tests.conftest import auth_header

    owner = await make_admin(email="org-owner@example.com", role=AdminRoles.owner)
    owner.full_name = "Nikhil Varma"
    await session.commit()
    h = auth_header(await mint_token(owner))
    made = await client.post("/api/v1/orgs/create", data={"name": "Model Engineering College", "type": "college", "city": "Kochi", "region": "Kerala"}, headers=h)
    assert made.status_code == 200, made.text
    mec = await session.get(Organizations, made.json()["id"])
    assert mec.created_by == owner.id and mec.region == "Kerala"
    small = Organizations(name="Small Arts College", type=OrgTypes.college)
    session.add(small)
    await session.flush()
    clubs = []
    for i in range(3):
        _, c = await make_club(name=f"MEC club {i}", email=f"mec{i}@example.com")
        c.org_id = mec.id
        clubs.append(c)
    _, c = await make_club(name="Arts club", email="arts@example.com")
    c.org_id = small.id
    plan = Plans(key="b20b-pro", name="Pro", price_monthly_paise=149900)
    session.add(plan)
    await session.flush()
    session.add(ClubSubscriptions(club_id=clubs[0].id, plan_id=plan.id, status=SubscriptionStatus.active, mrr_paise=149900))
    start, _end = term_bounds(datetime.now(timezone.utc))
    await make_event(club=clubs[1], created_by=owner, name="This term", event_datetime=start + timedelta(days=1))
    await make_event(club=clubs[1], created_by=owner, name="Last term", event_datetime=start - timedelta(days=1))
    await session.commit()

    one = (await client.get(f"/api/v1/orgs/{mec.id}", headers=h)).json()
    assert one["region"] == "Kerala" and one["created_by_name"] == "Nikhil Varma" and one["created_at"]
    a = (await client.get(f"/api/v1/orgs/admin/{mec.id}/analytics", headers=h)).json()
    assert a["paying_clubs"] == 1 and a["events_this_term"] == 1 and a["total_clubs"] == 3

    by_clubs = (await client.get("/api/v1/orgs/admin/list", params={"sort": "clubs"}, headers=h)).json()["items"]
    assert [o["id"] for o in by_clubs][:2] == [mec.id, small.id]
    assert by_clubs[0]["city"] == "Kochi" and by_clubs[0]["region"] == "Kerala" and by_clubs[0]["created_at"]
    asc = (await client.get("/api/v1/orgs/admin/list", params={"sort": "clubs", "order": "asc"}, headers=h)).json()["items"]
    assert [o["id"] for o in asc][-1] == mec.id
    named = (await client.get("/api/v1/orgs/admin/list", params={"sort": "name"}, headers=h)).json()["items"]
    assert [o["name"] for o in named] == sorted(o["name"] for o in named)
    assert (await client.get("/api/v1/orgs/admin/list", params={"sort": "created"}, headers=h)).status_code == 200
    assert (await client.get("/api/v1/orgs/admin/list", params={"sort": "bogus"}, headers=h)).status_code == 422

    assert (await client.put(f"/api/v1/orgs/block/{small.id}", json={"is_blocked": True}, headers=h)).status_code == 200
    rows = {o["id"]: o for o in (await client.get("/api/v1/orgs/admin/list", headers=h)).json()["items"]}
    assert rows[small.id]["blocked_at"] and rows[mec.id]["blocked_at"] is None
    await client.put(f"/api/v1/orgs/block/{small.id}", json={"is_blocked": False}, headers=h)
    await session.refresh(small)
    assert small.blocked_at is None

    r = await client.patch(f"/api/v1/orgs/admin/{small.id}/details", json={"region": "Tamil Nadu"}, headers=h)
    assert r.status_code == 200 and r.json()["region"] == "Tamil Nadu"


# ─── Club domains (CD1) and gateways (GW1) ───────────────────────────────


async def test_domains_say_when_they_began_failing_and_sort_problems_first(client, session, make_admin, make_club, mint_token):
    from datetime import datetime, timezone

    from app.api.club_domains import service as domains
    from app.api.club_domains.models import ACTIVE, FAILED, PENDING, ClubDomains
    from app.api.users.models import AdminRoles
    from tests.conftest import auth_header

    h = auth_header(await mint_token(await make_admin(email="cd1@example.com", role=AdminRoles.owner)))
    rows = {}
    for name, status in (("ok", ACTIVE), ("wait", PENDING), ("bad", FAILED)):
        _, club = await make_club(name=f"CD1 {name}", email=f"cd1-{name}@example.com")
        rows[name] = ClubDomains(club_id=club.id, host=f"{name}.example.org", status=status, records=[])
        session.add(rows[name])
    await session.flush()
    now = datetime.now(timezone.utc)
    live = {"id": "h1", "status": "active", "ssl": {"status": "active", "certificates": [{"expires_on": "2027-03-01T10:00:00Z"}]}}
    domains._apply(rows["ok"], live, now)
    assert rows["ok"].failing_since is None and rows["ok"].ssl_expires_at == datetime(2027, 3, 1, 10, tzinfo=timezone.utc)
    stuck = {"id": "h2", "status": "pending", "verification_errors": ["DNS points to the wrong place"], "ssl": {"status": "pending_validation"}}
    domains._apply(rows["wait"], stuck, now)
    assert rows["wait"].failing_since == now
    domains._apply(rows["wait"], stuck, now + timedelta(minutes=5))
    assert rows["wait"].failing_since == now  # kept from the first
    await domains._fail(rows["bad"], now - timedelta(days=1), "Never verified")
    assert rows["bad"].failing_since == now - timedelta(days=1)
    await session.commit()

    items = (await client.get("/api/v1/admin/club-domains", params={"sort": "problems"}, headers=h)).json()["items"]
    order = [i["host"] for i in items if i["host"].endswith(".example.org")]
    assert order == ["bad.example.org", "wait.example.org", "ok.example.org"]
    first = items[0]
    assert first["failing_since"] and "ssl_expires_at" in first
    domains._apply(rows["wait"], live, now)
    assert rows["wait"].failing_since is None


async def test_gateways_count_failures_name_who_disabled_and_sort_problems_first(client, session, make_admin, make_club, mint_token, monkeypatch):
    from app.api.payment_gateways import service as gw
    from app.api.payment_gateways.models import ACTIVE, ClubPaymentGateways
    from app.api.users.models import AdminRoles
    from tests.conftest import auth_header

    admin = await make_admin(email="gw1@example.com", role=AdminRoles.owner)
    admin.full_name = "Nikhil Varma"
    await session.commit()
    h = auth_header(await mint_token(admin))
    rows = {}
    for name in ("fine", "broken", "off"):
        _, club = await make_club(name=f"GW1 {name}", email=f"gw1-{name}@example.com")
        rows[name] = ClubPaymentGateways(club_id=club.id, key_id=f"rzp_live_{name}", webhook_secret_enc="x", webhook_token=f"tok{name}",
                                         status=ACTIVE)
        session.add(rows[name])
    await session.flush()
    await gw.mark_failed(session, rows["broken"], "Razorpay refused the keys", alert=False)
    first = rows["broken"].failing_since
    await gw.mark_failed(session, rows["broken"], "Razorpay refused the keys", alert=False)
    assert rows["broken"].failing_count == 2 and rows["broken"].failing_since == first
    await session.commit()
    r = await client.post(f"/api/v1/admin/payment-gateways/{rows['off'].club_id}/disable", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["disabled_by"] == {"id": admin.id, "name": "Nikhil Varma"}

    items = (await client.get("/api/v1/admin/payment-gateways", params={"sort": "problems"}, headers=h)).json()["items"]
    mine = [i for i in items if i["key_id"].startswith("rzp_live_")]
    assert [i["key_id"] for i in mine] == ["rzp_live_broken", "rzp_live_off", "rzp_live_fine"]
    assert mine[0]["failing_count"] == 2 and mine[0]["failing_since"]
    assert mine[1]["disabled_by"]["name"] == "Nikhil Varma" and mine[2]["failing_count"] == 0

    async def keys_ok(key_id, secret):
        return None

    monkeypatch.setattr(gw, "check_keys", keys_ok)
    monkeypatch.setattr(gw.crypto, "decrypt", lambda v: "secret")
    assert await gw._recheck(session, rows["broken"]) == "ok"
    assert rows["broken"].failing_count == 0 and rows["broken"].failing_since is None
