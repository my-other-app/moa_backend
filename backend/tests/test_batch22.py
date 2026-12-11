"""Batch 22: the admin redesign's last fields (M5, RV1, the coordinator's
additions), the app's Explore counts and the club redesign's asks."""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.api.admin_ops.models import PaymentDisputes
from app.api.payments.service import handle_razorpay_webhook
from tests.admin_ops_support import captured_payment, role_headers

API = "/api/v1"


def _dispute(name, *, dispute_id, payment_id, status, last4=None):
    payment = {"id": payment_id, "amount": 50000}
    if last4:
        payment["card"] = {"last4": last4, "network": "Visa"}
    return {
        "entity": "event", "event": name, "contains": ["payment", "dispute"],
        "payload": {
            "payment": {"entity": payment},
            "dispute": {"entity": {
                "id": dispute_id, "entity": "dispute", "payment_id": payment_id, "amount": 50000, "currency": "INR",
                "amount_deducted": 0, "reason_code": "fraud", "reason_description": "I didn't authorise this charge",
                "respond_by": int(time.time()) + 5 * 86400, "status": status, "phase": "chargeback",
                "created_at": int(time.time()),
            }},
        },
    }


# ─── 1. M5 disputes ──────────────────────────────────────────────────────


async def test_disputes_views_counts_and_the_readers_facts(client, session, make_admin, mint_token, make_user, make_club,
                                                            make_event, make_registration):
    club_user, club = await make_club(name="Dispute Views Club", email=f"dv-{uuid.uuid4().hex[:6]}@example.com")
    logs = []
    for _ in range(3):
        _, _, _, log = await captured_payment(session, make_user=make_user, make_event=make_event,
                                              make_registration=make_registration, club=club, club_user=club_user)
        logs.append(log)
    first = _dispute("payment.dispute.created", dispute_id="disp_v1", payment_id=logs[0].razorpay_payment_id,
                     status="open", last4="4410")
    first["payload"]["dispute"]["entity"]["created_at"] = int(time.time()) - 86400
    await handle_razorpay_webhook(session, first, event_id="evt_v1", signature="sig")
    await handle_razorpay_webhook(session, _dispute("payment.dispute.created", dispute_id="disp_v2",
                                                    payment_id=logs[1].razorpay_payment_id, status="open"),
                                  event_id="evt_v2", signature="sig")
    await handle_razorpay_webhook(session, _dispute("payment.dispute.under_review", dispute_id="disp_v2",
                                                    payment_id=logs[1].razorpay_payment_id, status="under_review"),
                                  event_id="evt_v3", signature="sig")
    await handle_razorpay_webhook(session, _dispute("payment.dispute.created", dispute_id="disp_v3",
                                                    payment_id=logs[2].razorpay_payment_id, status="open"),
                                  event_id="evt_v4", signature="sig")
    await handle_razorpay_webhook(session, _dispute("payment.dispute.closed", dispute_id="disp_v3",
                                                    payment_id=logs[2].razorpay_payment_id, status="closed"),
                                  event_id="evt_v5", signature="sig")

    h = await role_headers(make_admin, mint_token)
    answer = (await client.get(f"{API}/admin/disputes", params={"status": "open", "state": "answer"}, headers=h["viewer"])).json()
    assert answer["counts"] == {"answer": 1, "waiting": 1, "won": 0, "lost": 1}
    assert [i["razorpay_dispute_id"] for i in answer["items"]] == ["disp_v1"] and answer["total"] == 1
    item = answer["items"][0]
    assert item["state"] == "answer" and item["payer_says"] == "I didn't authorise this charge"
    assert item["card_last4"] == "4410" and item["card_owner"]["role"] == "guest" and item["card_owner"]["name"]
    assert item["charged_at"] is not None and item["earlier_disputes"] == 0
    assert item["club"]["plan_name"] == "Free" and item["club"]["plan_since"] is None
    assert item["plan_name"] is None and item["charge_for"] is None

    waiting = (await client.get(f"{API}/admin/disputes", params={"state": "waiting"}, headers=h["viewer"])).json()
    assert [i["razorpay_dispute_id"] for i in waiting["items"]] == ["disp_v2"]
    assert waiting["items"][0]["earlier_disputes"] == 1 and waiting["items"][0]["card_last4"] is None
    lost = (await client.get(f"{API}/admin/disputes", params={"state": "lost"}, headers=h["viewer"])).json()
    assert [i["state"] for i in lost["items"]] == ["lost"]
    assert (await client.get(f"{API}/admin/disputes", params={"state": "nope"}, headers=h["viewer"])).status_code == 422
    row = await session.scalar(select(PaymentDisputes).where(PaymentDisputes.razorpay_dispute_id == "disp_v1"))
    one = (await client.get(f"{API}/admin/disputes/{row.id}", headers=h["viewer"])).json()
    assert one["card_last4"] == "4410" and one["state"] == "answer"


async def test_a_subscription_dispute_names_the_plan_month_and_owner(session, make_club):
    from app.api.admin_ops import disputes
    from app.api.subscriptions.models import Plans, SubscriptionCharges

    owner, club = await make_club(name="Sub Dispute Club", email=f"sd-{uuid.uuid4().hex[:6]}@example.com")
    plan = Plans(key=f"pro{uuid.uuid4().hex[:4]}", name="Pro", price_monthly_paise=149900, price_yearly_paise=1499000)
    session.add(plan)
    await session.flush()
    charge = SubscriptionCharges(club_id=club.id, plan_id=plan.id, cycle="monthly", amount_paise=149900,
                                 razorpay_payment_id="pay_sub_d1",
                                 charged_at=datetime(2026, 12, 5, 4, 30, tzinfo=timezone.utc))
    session.add(charge)
    await session.commit()
    row = PaymentDisputes(razorpay_dispute_id="disp_sub1", razorpay_payment_id="pay_sub_d1", subscription_charge_id=charge.id,
                          club_id=club.id, status="open", notes=[], opened_at=datetime.now(timezone.utc))
    session.add(row)
    await session.commit()
    extra = await disputes._extras(session, [row])
    mine = extra["rows"][row.id]
    assert mine["plan_name"] == "Pro" and mine["charge_for"] == "December"
    assert mine["card_owner"] == {"name": owner.full_name, "role": "club owner"}
    assert disputes._charge_for(datetime(2026, 12, 5, tzinfo=timezone.utc), "yearly") == "the year from Dec 2026"


# ─── 2. RV1 revenue ──────────────────────────────────────────────────────


async def test_the_ledger_mrr_at_a_moment(session, make_club):
    from app.api.message_quota.models import MessageCreditPurchases
    from app.api.subscriptions import revenue
    from app.api.subscriptions.models import SubscriptionCharges

    _, club = await make_club(name="Ledger MRR Club", email=f"lm-{uuid.uuid4().hex[:6]}@example.com")
    at = datetime(2026, 11, 30, 18, 29, tzinfo=timezone.utc)
    for rid, pid, cycle, amount, refunded, status, ago in (
        ("sub_m", "p1", "monthly", 1000, 0, "captured", 40),     # older payment of sub_m: not counted
        ("sub_m", "p2", "monthly", 1000, 0, "captured", 10),     # its latest: 1000
        ("sub_y", "p3", "yearly", 12000, 0, "captured", 200),    # a twelfth: 1000
        ("sub_r", "p4", "monthly", 900, 400, "partially_refunded", 5),  # kept: 500
        ("sub_f", "p5", "monthly", 7000, 0, "failed", 3),        # never
        ("sub_o", "p6", "monthly", 3000, 0, "captured", 50),     # lapsed: not counted
    ):
        session.add(SubscriptionCharges(club_id=club.id, cycle=cycle, amount_paise=amount, refunded_paise=refunded,
                                        status=status, razorpay_payment_id=f"pay_lm_{pid}", razorpay_subscription_id=rid,
                                        charged_at=at - timedelta(days=ago)))
    session.add(MessageCreditPurchases(club_id=club.id, channel="email", quantity=1000, amount_paise=50000,
                                       refunded_paise=10000, status="paid", razorpay_order_id="order_lm_pack",
                                       paid_at=datetime(2026, 11, 3, tzinfo=timezone.utc)))
    await session.commit()
    assert await revenue.ledger_mrr_at(session, at) == 2500
    assert await revenue.ledger_mrr_at(session, at - timedelta(days=400)) == 0
    series = {row["month"]: row for row in await revenue.series(session, 3, datetime(2026, 12, 1, tzinfo=timezone.utc))}
    assert series["2026-11"]["credits_paise"] == 40000 and series["2026-12"]["credits_paise"] == 0


# ─── 3. Admin additions ──────────────────────────────────────────────────


async def test_a_settings_change_keeps_its_note(client, make_admin, mint_token):
    from tests.conftest import auth_header

    owner = await make_admin(email=f"set-note-{uuid.uuid4().hex[:6]}@example.com", role="owner")
    h = auth_header(await mint_token(owner))
    body = (await client.get(f"{API}/admin/settings", headers=h)).json()
    spec = next(s for s in body["settings"] if s["kind"] == "bool")
    r = await client.put(f"{API}/admin/settings/{spec['key']}", json={"value": not spec["value"], "note": "  Starter   now supports tickets "},
                         headers=h)
    assert r.status_code == 200, r.text
    r = await client.delete(f"{API}/admin/settings/{spec['key']}", params={"note": "Back to normal"}, headers=h)
    assert r.status_code == 200, r.text
    history = (await client.get(f"{API}/admin/settings", headers=h)).json()["history"]
    assert [x["note"] for x in history[:2]] == ["Back to normal", "Starter now supports tickets"]


async def test_trash_how_reason_and_delete_for_good(client, session, make_admin, mint_token, make_club, make_event):
    from app.api.clubs.models import Clubs
    from tests.conftest import auth_header

    owner = await make_admin(email=f"purge-owner-{uuid.uuid4().hex[:6]}@example.com", role="owner")
    h = auth_header(await mint_token(owner))
    _, applied = await make_club(name="Rejected Applicant", email=f"rej-{uuid.uuid4().hex[:6]}@example.com", is_verified=False)
    user_b, busy = await make_club(name="Busy Club", email=f"busy-{uuid.uuid4().hex[:6]}@example.com")
    await make_event(club=busy, created_by=user_b)
    await session.commit()
    r = await client.post(f"{API}/clubs/{applied.id}/reject", json={"reason": "not a student club"}, headers=h)
    assert r.status_code == 200, r.text
    assert (await client.delete(f"{API}/clubs/admin/{busy.id}", headers=h)).status_code == 200

    got = (await client.get(f"{API}/admin/trash/deleted-by", params={"kind": "club", "ids": f"{applied.id},{busy.id}"},
                            headers=h)).json()["items"]
    by_id = {x["id"]: x for x in got}
    assert by_id[applied.id]["how"] == "rejected" and by_id[applied.id]["reason"] == "not a student club"
    assert by_id[busy.id]["how"] == "deleted" and by_id[busy.id]["reason"] is None

    # A reason is required; a non-owner is refused; a live club isn't in the Trash.
    assert (await client.delete(f"{API}/admin/trash/club/{busy.id}", headers=h)).status_code == 422
    viewer = await make_admin(email=f"purge-viewer-{uuid.uuid4().hex[:6]}@example.com", role="support")
    assert (await client.delete(f"{API}/admin/trash/club/{busy.id}", params={"reason": "spam"},
                                headers=auth_header(await mint_token(viewer)))).status_code == 403
    assert (await client.delete(f"{API}/admin/trash/planet/1", params={"reason": "spam"}, headers=h)).status_code == 404
    # The busy club still has its event: refused, nothing removed.
    r = await client.delete(f"{API}/admin/trash/club/{busy.id}", params={"reason": "duplicate account"}, headers=h)
    assert r.status_code == 409 and r.json()["error_code"] == "STILL_REFERENCED", r.text
    assert "events" in r.json()["errors"]["tables"]
    # The applicant had nothing: gone for good, and logged with the reason.
    r = await client.request("DELETE", f"{API}/admin/trash/club/{applied.id}", json={"reason": "spam application"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["removed_for_good_at"]
    assert await session.scalar(select(Clubs.id).where(Clubs.id == applied.id).execution_options(include_deleted=True)) is None
    again = (await client.get(f"{API}/admin/trash/deleted-by", params={"kind": "club", "ids": f"{applied.id}"}, headers=h)).json()
    assert again["items"][0]["removed_for_good_at"]
    assert (await client.delete(f"{API}/admin/trash/club/{applied.id}", params={"reason": "again"}, headers=h)).status_code == 404


async def test_integrations_figures(client, session, make_admin, mint_token, make_club):
    from app.api.partner import usage
    from app.api.partner.models import PartnerAllocations, PartnerUsageDaily
    from app.api.webhooks_out.models import WebhookEndpoints
    from tests.conftest import auth_header

    _, club = await make_club(name="API Club", email=f"api-{uuid.uuid4().hex[:6]}@example.com")
    session.add(PartnerAllocations(club_id=club.id, enabled=True))
    today = usage.today()
    for ago, n in ((0, 600), (5, 1000), (40, 700), (59, 300), (61, 5000)):
        session.add(PartnerUsageDaily(day=today - timedelta(days=ago), client_id=f"k{ago}", club_id=club.id, client_type="key",
                                      requests=n))
    session.add(WebhookEndpoints(club_id=club.id, url="https://hooks.example.com/x", secret_enc="x", enabled=True,
                                 failing_since=datetime.now(timezone.utc) - timedelta(hours=3)))
    await session.commit()
    h = auth_header(await mint_token(await make_admin(email=f"int-{uuid.uuid4().hex[:6]}@example.com", role="owner")))
    row = next(c for c in (await client.get(f"{API}/admin/integrations/clubs", headers=h)).json()["clubs"] if c["club"]["id"] == club.id)
    assert row["since"] and row["requests_30d"] == 1600 and row["webhook_failing"] is True
    assert row["requests_per_min"] > 0
    used = (await client.get(f"{API}/admin/integrations/usage", params={"days": 30}, headers=h)).json()
    assert used["previous_requests"] == 1000


async def test_backups_label_author_and_expiry(client, make_admin, mint_token, tmp_path, monkeypatch):
    from app.api.backups import service
    from tests.conftest import auth_header

    monkeypatch.setattr(service.settings, "BACKUP_DIR", str(tmp_path), raising=False)
    monkeypatch.setattr(service.settings, "BACKUP_KEEP_DAYS", 30, raising=False)
    name = "backup-20261201-182000.dump"

    async def fake_create():
        (tmp_path / name).write_bytes(b"x" * 10)
        return service.Backup(name=name, size_bytes=10, created_at=datetime.now(timezone.utc))

    async def no_copy(backup, **_):
        return None

    monkeypatch.setattr(service, "create_backup", fake_create)
    monkeypatch.setattr(service, "copy_offsite", no_copy)
    owner = await make_admin(email=f"bk-{uuid.uuid4().hex[:6]}@example.com", role="owner")
    h = auth_header(await mint_token(owner))
    made = await client.post(f"{API}/admin/backups", json={"label": "Before plan price change"}, headers=h)
    assert made.status_code == 200, made.text
    assert made.json()["label"] == "Before plan price change" and made.json()["created_by"]["id"] == owner.id
    listed = (await client.get(f"{API}/admin/backups", headers=h)).json()
    assert listed["keep_days"] == 30
    item = listed["items"][0]
    assert item["label"] == "Before plan price change" and item["expires_at"]
    assert (await client.post(f"{API}/admin/backups/{name}/pin", headers=h)).json()["expires_at"] is None


async def test_backup_prune_by_age_keeps_the_newest_and_pinned(tmp_path, monkeypatch):
    import os

    from app.api.backups import service
    from scripts import backup as script

    monkeypatch.setattr(service.settings, "BACKUP_DIR", str(tmp_path), raising=False)
    now = time.time()
    names = []
    for i, days in enumerate((50, 40, 35)):
        name = f"backup-2026010{i + 1}-000000.dump"
        (tmp_path / name).write_bytes(b"x")
        os.utime(tmp_path / name, (now - days * 86400, now - days * 86400))
        names.append(name)
    (tmp_path / f".{names[1]}.pin").touch()
    gone = script.prune(0, keep_days=30)
    assert gone == [names[0]]


async def test_speaker_list_cities(client, session, make_admin, mint_token):
    from app.api.speakers.models import SpeakerProfiles
    from tests.conftest import auth_header

    for i, city in enumerate(("Kochi", "Kochi", " Trivandrum ", "Kozhikode", None)):
        session.add(SpeakerProfiles(slug=f"cities-{uuid.uuid4().hex[:6]}", name=f"Speaker {i}", name_key=f"speaker {i}", city=city))
    session.add(SpeakerProfiles(slug=f"cities-{uuid.uuid4().hex[:6]}", name="Gone", name_key="gone", city="Mumbai",
                                deleted_at=datetime.now(timezone.utc)))
    await session.commit()
    h = auth_header(await mint_token(await make_admin(email=f"spk-{uuid.uuid4().hex[:6]}@example.com", role="owner")))
    first = (await client.get(f"{API}/admin/speakers", params={"page_size": 2}, headers=h)).json()
    assert first["cities"] == ["Kochi", "Kozhikode", "Trivandrum"]
    assert "cities" not in (await client.get(f"{API}/admin/speakers", params={"page": 2, "page_size": 2}, headers=h)).json()


# ─── 4. App Explore D2-D5 ────────────────────────────────────────────────

from tests.test_discover import background, net, world  # noqa: E402,F401  (fixtures)

DISCOVER = "/api/v1/discover"
_BLR = (12.9716, 77.5946)


async def test_place_counts_and_online(client, session, world):
    from app.api.discover import cache

    cache.shared.forget(("places",))
    r = await client.get(f"{DISCOVER}/places")
    assert r.status_code == 200, r.text
    body = r.json()
    by = {p["slug"]: p for p in body["places"]}
    assert by["kochi"]["state"] == "Kerala" and list(by)[0] == "kochi"
    # Hack Night is in Koramangala; Mysuru Jam is too far from any city here.
    assert by["bengaluru"]["upcoming"] == 1 and by["kochi"]["upcoming"] == 0
    assert body["online"] == 1


async def test_no_results_say_what_taking_a_filter_off_finds(client, session, world):
    r = await client.get(f"{DISCOVER}/events", params={"q": "Hack", "price": "paid", "lat": _BLR[0], "lng": _BLR[1], "radius_km": 25})
    body = r.json()
    assert r.status_code == 200 and body["total"] == 0, r.text
    relax = {x["drop"]: x["total"] for x in body["relax"]}
    assert set(relax) == {"q", "price", "radius"}
    assert relax["price"] == 1 and relax["radius"] == 0
    found = (await client.get(f"{DISCOVER}/events", params={"q": "Hack"})).json()
    assert found["total"] == 1 and found["relax"] is None


async def test_club_groups_college_then_around(client, session, world, make_user, mint_token):
    from app.api.clubs.models import Clubs
    from app.api.orgs.models import Organizations, OrgTypes
    from app.api.users.models import UserProfiles
    from tests.conftest import auth_header

    org = Organizations(name="College of Engineering Trivandrum", short_name="CET", type=OrgTypes.college)
    session.add(org)
    await session.flush()
    circuit = await session.scalar(select(Clubs).where(Clubs.name == "Circuit Society"))
    circuit.org_id = org.id
    reader = await make_user(email=f"grp-{uuid.uuid4().hex[:6]}@example.com")
    session.add(UserProfiles(user_id=reader.id, full_name="Reader", org_id=org.id))
    await session.commit()
    signed_in = (await client.get(f"{DISCOVER}/clubs", params={"radius_km": 0, "lat": _BLR[0], "lng": _BLR[1]},
                                  headers=auth_header(await mint_token(reader)))).json()
    groups = {i["name"]: (i["group"], i["group_kind"]) for i in signed_in["items"]}
    assert groups["Circuit Society"] == ("At CET", "college")
    city = signed_in["where"]["city"]
    assert groups["Rhythm Collective"] == ((f"Around {city}", "around") if city else (None, None))
    signed_out = (await client.get(f"{DISCOVER}/clubs", params={"radius_km": 0})).json()
    assert all(i["group_kind"] != "college" for i in signed_out["items"])


async def test_topic_followers_and_following(client, session, make_user, mint_token):
    from app.api.interests import topics
    from app.api.interests.models import InterestCategory, Interests
    from app.api.users.models import UserInterests
    from tests.conftest import auth_header

    topic = InterestCategory(name="Robotics B22", slug=f"robotics-{uuid.uuid4().hex[:4]}", sort_order=1)
    session.add(topic)
    await session.flush()
    a = Interests(name="Drones B22", slug=f"drones-{uuid.uuid4().hex[:4]}", category_id=topic.id, sort_order=1)
    b = Interests(name="Arduino B22", slug=f"arduino-{uuid.uuid4().hex[:4]}", category_id=topic.id, sort_order=2)
    session.add_all([a, b])
    await session.flush()
    fan = await make_user(email=f"fan-{uuid.uuid4().hex[:6]}@example.com")
    other = await make_user(email=f"oth-{uuid.uuid4().hex[:6]}@example.com")
    stranger = await make_user(email=f"str-{uuid.uuid4().hex[:6]}@example.com")
    session.add_all([UserInterests(user_id=fan.id, interest_id=a.id), UserInterests(user_id=fan.id, interest_id=b.id),
                     UserInterests(user_id=other.id, interest_id=b.id)])
    await session.commit()
    topics.forget()
    out = (await client.get(f"/api/v1/interests/topics/{topic.slug}")).json()
    assert out["followers"] == 2 and out["following"] is None, out
    mine = (await client.get(f"/api/v1/interests/topics/{topic.slug}", headers=auth_header(await mint_token(fan)))).json()
    assert mine["following"] is True
    theirs = await client.get(f"/api/v1/interests/topics/{topic.slug}", headers=auth_header(await mint_token(stranger)))
    assert theirs.json()["following"] is False and "private" in theirs.headers["cache-control"]


# ─── 5. Club ticket and update asks ──────────────────────────────────────

from tests.test_batch13_update_channels import _base, world as door_world  # noqa: E402,F401


async def test_short_links_walk_ins_reach_and_ended_at(client, session, door_world, monkeypatch):
    from app.api.analytics import service as analytics
    from app.api.links import service as links_service
    from app.api.links.models import TrackingLinks
    from app.api.ticketing import hidden

    w = door_world
    event, h = w["event"], w["h"]
    first = (await client.get(f"/api/v1/events/{event.id}/ticketing/types", headers=h)).json()["types"]
    put = await client.put(f"/api/v1/events/{event.id}/ticketing/types",
                           json={"types": [{"id": first[0]["id"], "name": first[0]["name"]}, {"name": "Speakers", "is_hidden": True}]},
                           headers=h)
    assert put.status_code == 200, put.text
    listed = (await client.get(f"/api/v1/events/{event.id}/ticketing/types", headers=h)).json()["types"]
    by = {t["name"]: t for t in listed}
    assert by[first[0]["name"]]["short_link"] is None and "/l/" in by["Speakers"]["short_link"]
    again = (await client.get(f"/api/v1/events/{event.id}/ticketing/types", headers=h)).json()["types"]
    assert {t["name"]: t["short_link"] for t in again}["Speakers"] == by["Speakers"]["short_link"]
    link = await session.scalar(select(TrackingLinks).where(TrackingLinks.ticket_type_id == by["Speakers"]["id"]))
    to = links_service.destination(link, None, event.slug)
    assert f"ticket_type={by['Speakers']['id']}" in to and hidden.key_for(event.id, by["Speakers"]["id"]) in to

    # A walk-up counted per type.
    reg = w["regs"][0]
    reg.walk_up = True
    await session.commit()
    sales = (await client.get(f"/api/v1/events/{event.id}/ticketing/sales", headers=h)).json()
    assert sales["totals"]["walk_ins"] == 1 and sum(t["walk_ins"] for t in sales["types"]) + 0 <= 1

    # Reach per audience on the updates page.
    page = (await client.get(_base(w), headers=h)).json()
    reach = page["reach"]
    assert set(reach) == {"checked_in", "not_checked_in", "registered"}
    assert all(reach["registered"][k] == reach["checked_in"].get(k, 0) + reach["not_checked_in"].get(k, 0)
               for k in reach["registered"])

    # ended_at: null before the end; the scheduled end after it with no late scans.
    before = await analytics._summary(session, event, datetime.now(timezone.utc) - timedelta(days=400))
    assert before["ended_at"] is None
    after = await analytics._summary(session, event, datetime.now(timezone.utc) + timedelta(days=400))
    assert after["ended_at"] == after["ends_at"]


# ─── 6. Decided follow-ups ───────────────────────────────────────────────


async def test_prize_given_tick(client, session, door_world):
    from app.api.games.models import GamePrizes

    w = door_world
    event, h, reg = w["event"], w["h"], w["regs"][0]
    url = f"/api/v1/events/{event.id}/games/prizes/cards/{reg.id}"
    first = await client.post(url, headers=h)
    assert first.status_code == 200, first.text
    again = await client.post(url, headers=h)
    assert again.json()["given_at"] == first.json()["given_at"]
    assert (await client.post(f"/api/v1/events/{event.id}/games/prizes/chess/{reg.id}", headers=h)).status_code == 422
    assert (await client.post(f"/api/v1/events/{event.id}/games/prizes/cards/{uuid.uuid4()}", headers=h)).status_code == 404
    listed = (await client.get(f"/api/v1/events/{event.id}/games/prizes", headers=h)).json()
    assert listed["total"] == 1
    assert (await client.delete(url, headers=h)).json() == {"removed": True}
    assert await session.scalar(select(GamePrizes.id)) is None


async def test_daily_takings_gross_refunds_net(session, make_club):
    from app.api.admin_alerts import watch
    from app.api.admin_alerts.models import AdminNotifications
    from app.api.admin_ops.models import PaymentRefunds
    from app.api.subscriptions.models import SubscriptionCharges

    _, club = await make_club(name="Takings Club", email=f"tk-{uuid.uuid4().hex[:6]}@example.com")
    now = datetime(2026, 12, 11, 4, 0, tzinfo=timezone.utc)  # 09:30 IST
    yesterday = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)
    session.add(SubscriptionCharges(club_id=club.id, amount_paise=100000, razorpay_payment_id="pay_tk1", charged_at=yesterday))
    session.add(PaymentRefunds(payment_log_id=uuid.uuid4(), razorpay_payment_id="pay_tk_r", kind="ticket", amount=150,
                               reason="cancelled", created_at=yesterday))
    await session.commit()
    assert await watch.daily_takings(session, now)
    row = await session.scalar(select(AdminNotifications).where(AdminNotifications.kind == "daily_takings"))
    assert row.data["gross_paise"] == 100000 and row.data["refunds_paise"] == 15000 and row.data["net_paise"] == 85000
    assert "refunds ₹150 · net ₹850" in row.body
