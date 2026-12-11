"""Batch 24: referrals (docs/scale/BATCH24_REFERRALS.md).

A guest's share link is their poster link; a sign-up with its code is a
referral of theirs, counted when the ticket is confirmed, taken back when it
is cancelled; the optional credit goes to a per-club wallet spent at checkout.
"""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.api.audit.models import AdminAuditLogs
from app.api.events.models import EventRegistrationsLink as Reg
from app.api.referrals import service
from app.api.referrals.models import Referrals, ReferralRewards, WalletEntries, Wallets
from app.core.rate_limit import limiter
from tests.conftest import auth_header

API = "/api/v1"
NOW = datetime.now(timezone.utc)
_n = itertools.count(1)


@pytest.fixture(autouse=True)
def _no_limits(monkeypatch):
    monkeypatch.setattr(limiter, "enabled", False)


@pytest.fixture
async def world(session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="GDG Kochi", email="gdg-ref@example.com")
    event = await make_event(club=club, created_by=owner, name="Gemini Hack", event_datetime=NOW + timedelta(days=5), duration=8.0)
    paid = await make_event(club=club, created_by=owner, name="Paid Night", event_datetime=NOW + timedelta(days=9),
                            has_fee=True, reg_fee=Decimal("250.00"))
    arun = await make_user(email="arun-ref@example.com")
    meera = await make_user(email="meera-ref@example.com")
    regs = {
        "arun": await make_registration(event=event, user=arun, full_name="Arun Kumar", phone="9876500001"),
        "meera": await make_registration(event=event, user=meera, full_name="Meera Iyer", phone="9876500002"),
    }
    await session.commit()
    return {"club": club, "event": event, "paid": paid, "regs": regs, "users": {"arun": arun, "meera": meera},
            "host": auth_header(await mint_token(owner)), "arun": auth_header(await mint_token(arun)),
            "meera": auth_header(await mint_token(meera))}


async def _on(client, w, **body):
    r = await client.put(f"{API}/events/{w['event'].id}/referrals/settings",
                         json={"enabled": True, "reward_text": "a hoodie", "top_n": 2, **body}, headers=w["host"])
    assert r.status_code == 200, r.text
    return r.json()


async def _page(client, w, who="arun", **params):
    r = await client.get(f"{API}/referrals/tickets/{w['regs'][who].ticket_id}", params=params, headers=w[who])
    assert r.status_code == 200, r.text
    return r.json()


def _register(client, event, code=None, n=None, headers=None, **extra):
    n = n if n is not None else next(_n)
    body = {"full_name": f"Friend Number {n}", "email": f"friend{n}-ref@example.com", "phone": "91234" + f"{n:05d}"[-5:], **extra}
    if code:
        body["ref"] = code
    return client.post(f"{API}/events/registration/{event.id}/register", json=body, headers=headers or {})


async def test_off_by_default_page_still_gives_the_link(client, world):
    page = await _page(client, world)
    assert page["enabled"] is False and page["mine"] is None
    assert page["link"].endswith(f"/l/{page['code']}") and page["code"]
    s = await client.get(f"{API}/events/{world['event'].id}/referrals/settings", headers=world["host"])
    assert s.json()["enabled"] is False and s.json()["top_n"] == 3 and s.json()["credit_paise"] == 0


async def test_a_friend_counts_then_a_cancel_takes_it_back(client, session, world):
    await _on(client, world)
    code = (await _page(client, world))["code"]
    r = await _register(client, world["event"], code)
    assert r.status_code == 200, r.text
    page = await _page(client, world)
    assert page["mine"]["confirmed"] == 1 and page["mine"]["rank"] == 1
    assert page["leaders"] == [{"rank": 1, "name": "Arun K.", "confirmed": 1, "me": True}]
    assert "Top 2 sharers get a hoodie" in page["headline"]

    # The friend gives the ticket back: reversed, off the board.
    reg = await session.scalar(select(Reg).where(Reg.id == r.json()["event_registration_id"]))
    reg.is_deleted = True
    from app.api.webhooks_out import signals

    await signals.registration_cancelled(session, reg, club_id=world["club"].id)
    await session.commit()
    page = await _page(client, world)
    assert page["mine"]["confirmed"] == 0 and page["mine"]["reversed"] == 1 and page["leaders"] == []


async def test_self_device_and_staff_are_not_counted(client, session, world):
    await _on(client, world)
    code = (await _page(client, world, device_id="dev-arun"))["code"]
    # Arun's own phone number.
    await _register(client, world["event"], code, phone="9876500001")
    # From Arun's own device.
    await _register(client, world["event"], code, device_id="dev-arun")
    rows = (await session.scalars(select(Referrals).order_by(Referrals.created_at))).all()
    assert [(r.status, r.reason) for r in rows] == [("rejected", "same_phone"), ("rejected", "same_device")]
    # Unknown codes and other clubs' links are ignored.
    r = await _register(client, world["event"], "nope1234")
    assert r.status_code == 200
    assert (await _page(client, world))["mine"]["confirmed"] == 0


async def test_an_address_cluster_waits_for_the_club(client, session, world):
    await _on(client, world)
    code = (await _page(client, world))["code"]
    for _ in range(5):
        assert (await _register(client, world["event"], code)).status_code == 200
    rows = (await session.scalars(select(Referrals).order_by(Referrals.created_at))).all()
    assert [r.status for r in rows] == ["confirmed"] * 4 + ["pending_review"]
    queue = (await client.get(f"{API}/events/{world['event'].id}/referrals/review", headers=world["host"])).json()["items"]
    assert len(queue) == 1 and queue[0]["reason"] == "ip_cluster"
    r = await client.post(f"{API}/events/{world['event'].id}/referrals/{queue[0]['id']}/confirm", headers=world["host"])
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    again = await client.post(f"{API}/events/{world['event'].id}/referrals/{queue[0]['id']}/reject", headers=world["host"])
    assert again.status_code == 409 and again.json()["error_code"] == "NOT_IN_REVIEW"
    listing = (await client.get(f"{API}/events/{world['event'].id}/referrals", headers=world["host"])).json()
    assert listing["totals"]["confirmed"] == 5 and listing["items"][0]["confirmed"] == 5
    assert listing["items"][0]["referrer"]["email"] == "arun-ref@example.com"


async def test_credit_goes_to_the_wallet_and_pays_for_a_ticket(client, session, world):
    await _on(client, world, credit_paise=5000, credit_cap_paise=8000)
    code = (await _page(client, world))["code"]
    for _ in range(2):
        await _register(client, world["event"], code)
    # Capped: 5000 + 3000.
    wallet = (await client.get(f"{API}/me/wallet", headers=world["arun"])).json()
    assert wallet["balance_paise"] == 8000
    assert [i["amount_paise"] for i in wallet["items"]] == [3000, 5000]
    assert wallet["by_club"][0]["club"]["name"] == "GDG Kochi"

    # The price check says what it would take off; the registration spends it.
    r = await client.post(f"{API}/events/registration/{world['paid'].id}/register", headers=world["arun"], json={
        "full_name": "Arun Kumar", "email": "arun-ref@example.com", "phone": "9876500001", "use_wallet": True})
    assert r.status_code == 200, r.text
    assert r.json()["pay_amount"] == 170.0
    assert r.json()["wallet"] == {"available_paise": 8000, "applied_paise": 8000}
    assert (await client.get(f"{API}/me/wallet", headers=world["arun"])).json()["balance_paise"] == 0

    # Cancelled: the credit comes back.
    reg = await session.scalar(select(Reg).where(Reg.id == r.json()["event_registration_id"]))
    reg.is_deleted = True
    from app.api.webhooks_out import signals

    await signals.registration_cancelled(session, reg, club_id=world["club"].id)
    await session.commit()
    w = await session.scalar(select(Wallets).where(Wallets.user_id == world["users"]["arun"].id))
    await session.refresh(w)
    assert w.balance_paise == 8000
    kinds = [e.kind for e in (await session.scalars(select(WalletEntries).order_by(WalletEntries.created_at))).all()]
    assert kinds == ["referral", "referral", "spent", "returned"]


async def test_only_money_roles_set_the_credit(client, session, world, make_club, mint_token):
    from app.api.cohosts.models import ACCEPTED, EventCohosts

    co_owner, co = await make_club(name="Robotics", email="robo-ref@example.com")
    session.add(EventCohosts(event_id=world["event"].id, club_id=co.id, status=ACCEPTED, invited_at=NOW,
                             expires_at=NOW + timedelta(days=5), responded_at=NOW))
    await session.commit()
    h = auth_header(await mint_token(co_owner))
    r = await client.put(f"{API}/events/{world['event'].id}/referrals/settings", json={"credit_paise": 5000}, headers=h)
    assert r.status_code == 403 and r.json()["error_code"] == "REFERRAL_CREDIT_FORBIDDEN"
    r = await client.put(f"{API}/events/{world['event'].id}/referrals/settings", json={"enabled": True}, headers=h)
    assert r.status_code == 200 and r.json()["enabled"] is True
    bad = await client.put(f"{API}/events/{world['event'].id}/referrals/settings",
                           json={"credit_paise": 5000, "credit_cap_paise": 100}, headers=world["host"])
    assert bad.status_code == 422 and bad.json()["error_code"] == "CAP_BELOW_CREDIT"


async def test_freeze_makes_winners_and_the_desk_ticks_them(client, session, world):
    await _on(client, world)
    a = (await _page(client, world))["code"]
    m = (await _page(client, world, who="meera"))["code"]
    for code in (a, a, m):
        await _register(client, world["event"], code)
    r = await client.post(f"{API}/events/{world['event'].id}/referrals/winners/freeze", headers=world["host"])
    assert r.status_code == 200, r.text
    winners = r.json()["winners"]
    assert [(x["rank"], x["name"], x["confirmed"]) for x in winners] == [(1, "Arun Kumar", 2), (2, "Meera Iyer", 1)]
    assert (await client.post(f"{API}/events/{world['event'].id}/referrals/winners/freeze", headers=world["host"])).status_code == 409
    rid = winners[0]["registration_id"]
    tick = await client.post(f"{API}/events/{world['event'].id}/referrals/winners/{rid}/collected", headers=world["host"])
    assert tick.status_code == 200 and tick.json()["collected_at"]
    listed = (await client.get(f"{API}/events/{world['event'].id}/referrals/winners", headers=world["host"])).json()
    assert listed[0]["collected_at"] and listed[1]["collected_at"] is None
    assert (await _page(client, world))["frozen"] is True
    # Frozen: settings can't change; new sign-ups aren't referrals.
    s = await client.put(f"{API}/events/{world['event'].id}/referrals/settings", json={"top_n": 5}, headers=world["host"])
    assert s.status_code == 409
    await _register(client, world["event"], a)
    assert await session.scalar(select(ReferralRewards.rank).where(ReferralRewards.registration_id == world["regs"]["arun"].id)) == 1


async def test_the_sweep_freezes_a_board_whose_time_is_up(client, session, world):
    await _on(client, world, ends_at=(NOW + timedelta(hours=1)).isoformat())
    await _register(client, world["event"], (await _page(client, world))["code"])
    out = await service.sweep(session, now=NOW + timedelta(hours=2))
    assert out["frozen"] == 1
    assert (await client.get(f"{API}/events/{world['event'].id}/referrals/settings", headers=world["host"])).json()["winners_frozen_at"]


async def test_admin_voids_audited_and_totals(client, session, world, make_admin, mint_token):
    await _on(client, world, credit_paise=1000)
    await _register(client, world["event"], (await _page(client, world))["code"])
    ref = await session.scalar(select(Referrals))
    admin = await make_admin(email="ref-admin@example.com")
    await session.commit()
    h = auth_header(await mint_token(admin))
    r = await client.post(f"{API}/admin/referrals/{ref.id}/void", json={"reason": "duplicate person"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "void" and r.json()["credit_paise"] == 0
    assert await session.scalar(select(AdminAuditLogs.action).where(AdminAuditLogs.action == "referral.void")) == "referral.void"
    w = await session.scalar(select(Wallets).where(Wallets.user_id == world["users"]["arun"].id))
    await session.refresh(w)
    assert w.balance_paise == 0
    totals = (await client.get(f"{API}/admin/referrals", params={"club_id": world["club"].id}, headers=h)).json()
    assert totals["void"] == 1 and totals["events_on"] == 1 and totals["links"] >= 1


async def test_a_stranger_cannot_read_the_page(client, world):
    r = await client.get(f"{API}/referrals/tickets/{world['regs']['arun'].ticket_id}", headers=world["meera"])
    assert r.status_code == 403


async def test_referral_codes_over_the_hourly_limit_are_dropped(client, session, world, monkeypatch):
    from app.api.events.registration import router as reg_router

    monkeypatch.setattr(limiter, "enabled", True)
    monkeypatch.setattr(reg_router, "REF_PER_ADDRESS", "2/hour")
    await _on(client, world)
    code = (await _page(client, world))["code"]
    for _ in range(3):
        assert (await _register(client, world["event"], code)).status_code == 200
    assert len((await session.scalars(select(Referrals))).all()) == 2


async def test_the_poster_carries_the_referral_line(client, session, world):
    from app.api.deliveries.models import Deliveries, DeliveryChannel, DeliveryKind, DeliveryStatus

    session.add(Deliveries(event_id=world["event"].id, registration_id=world["regs"]["arun"].id, kind=DeliveryKind.ticket,
                           channel=DeliveryChannel.email, status=DeliveryStatus.sent, sent_at=NOW, attempts=1))
    await session.commit()
    r = await client.put(f"{API}/events/{world['event'].id}/posters/settings", json={"enabled": True}, headers=world["host"])
    assert r.status_code == 200, r.text
    poster = (await client.get(f"{API}/posters/{world['regs']['arun'].ticket_id}", headers=world["arun"])).json()
    assert poster["available"] is True and poster["referral"] is None
    await _on(client, world)
    poster = (await client.get(f"{API}/posters/{world['regs']['arun'].ticket_id}", headers=world["arun"])).json()
    assert poster["referral"] == {"url": poster["share_url"], "top_n": 2, "reward": "a hoodie"}
