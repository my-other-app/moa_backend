"""Batch 19 (docs/scale/BATCH19.md): email-code sign-in, the daily follower
digest, and stats.online_upcoming (tests/test_discover.py). The fix to
batch 18 (announcements to registrants stay transactional) is in
tests/test_batch18.py."""
import asyncio
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest
from sqlalchemy import func, select

from app.api.audit.models import AdminAuditLogs
from app.api.auth import login_code, password_reset
from app.api.club_optouts import service as optouts
from app.api.club_optouts.models import ClubEmailOptOuts
from app.api.clubs.models import ClubUsersLink
from app.api.events.models import EventRegistrationsLink
from app.api.follower_digest import service as digest
from app.api.follower_digest.models import FollowerDigests
from app.api.security.models import SignInAttempts
from app.api.users.models import SigninProviders, UserTypes, Users
from app.core import jobs
from app.core.email import email as email_mod
from app.db.listeners import add_loader_criteria

API = "/api/v1"
CODE = f"{API}/auth/email/login-code"
LOGIN = f"{API}/auth/email/login"


@pytest.fixture(autouse=True)
def _as_production(session):
    add_loader_criteria(session)


@pytest.fixture(autouse=True)
def background(monkeypatch, session):
    """The work after the 204 runs on the test's own session."""
    lock = asyncio.Lock()

    @asynccontextmanager
    async def scope():
        async with lock:
            yield session

    monkeypatch.setattr(password_reset, "session_scope", scope)


@pytest.fixture
def mail(monkeypatch):
    sent: list[dict] = []

    def send(**kwargs):
        sent.append(kwargs)
        return {"MessageId": f"m-{len(sent)}"}

    monkeypatch.setattr(email_mod, "send_email", send)
    return sent


def _code(mail, to: str) -> str:
    m = [m for m in mail if m["recipients"] == [to] and "sign-in code" in m["subject"]][-1]
    return re.search(r"\b(\d{6})\b", m["subject"]).group(1)


def _wrong(code: str) -> str:
    return "000000" if code != "000000" else "111111"


async def _ask(client, email, ip="203.0.113.20"):
    r = await client.post(CODE, json={"email": email}, headers={"X-Forwarded-For": ip})
    assert r.status_code == 204, r.text
    assert r.content == b""


async def _login(client, email, code, ip="203.0.113.20", **extra):
    return await client.post(LOGIN, json={"email": email, "code": code, **extra}, headers={"X-Forwarded-For": ip})


# ─── Email-code sign-in ──────────────────────────────────────────────────


async def test_an_unknown_address_signs_up_with_its_code_and_brings_its_guest_tickets(client, session, mail, make_user, make_club, make_event, make_registration):
    address = f"New.Person-{uuid.uuid4().hex[:6]}@Example.com"
    owner, club = await make_club(name="B19 Guests", email=f"b19g-{uuid.uuid4().hex[:6]}@example.com")
    event = await make_event(club=club, created_by=owner, name="Guest Night", event_datetime=datetime.now(timezone.utc) + timedelta(days=2))
    guest = await make_user(email=address.lower(), username=f"g{uuid.uuid4().hex[:8]}", user_type=UserTypes.guest)
    reg = await make_registration(event=event, user=guest)
    await session.commit()

    await _ask(client, address)
    code = _code(mail, address.lower())
    assert "We'll make your MyOtherApp account" in mail[-1]["text"]
    r = await _login(client, address, code, full_name="Neha Pillai")
    assert r.status_code == 200, r.text
    assert r.json()["access_token"] and r.json()["refresh_token"]
    assert "access_token" in r.cookies

    user = await session.scalar(select(Users).where(Users.email == address.lower(), Users.user_type == UserTypes.app_user))
    assert user is not None and user.full_name == "Neha Pillai" and user.password is None
    assert user.provider == SigninProviders.email and user.email_verified_at is not None
    # The guest's ticket came with the address, as after Google sign-in.
    await session.refresh(reg)
    assert reg.user_id == user.id
    assert await session.scalar(select(AdminAuditLogs.id).where(AdminAuditLogs.action == "auth.email_code_signup", AdminAuditLogs.entity_id == str(user.id)))
    assert await session.scalar(select(SignInAttempts.id).where(SignInAttempts.user_id == user.id, SignInAttempts.method == "email_code",
                                                                 SignInAttempts.result == "signed_in"))
    # A code is good once.
    again = await _login(client, address, code)
    assert again.status_code == 400 and again.json()["error_code"] == "CODE_EXPIRED"


async def test_the_answer_is_the_same_for_any_address_and_codes_are_rationed(client, session, mail, make_user):
    known = await make_user(email=f"b19-known-{uuid.uuid4().hex[:6]}@example.com")
    await session.commit()
    await _ask(client, known.email)
    await _ask(client, f"b19-nobody-{uuid.uuid4().hex[:6]}@example.com")
    await _ask(client, "not an address")
    assert len(mail) == 2
    # Within the minute: 204 again, and nothing goes.
    await _ask(client, known.email)
    assert len(mail) == 2


async def test_five_wrong_codes_kill_it(client, session, mail, make_user):
    user = await make_user(email=f"b19-wrong-{uuid.uuid4().hex[:6]}@example.com")
    user.provider = SigninProviders.google
    await session.commit()
    await _ask(client, user.email)
    code = _code(mail, user.email)
    for left in (4, 3, 2, 1):
        r = await _login(client, user.email, _wrong(code), ip=f"198.51.100.{left}")
        assert r.status_code == 400 and r.json()["error_code"] == "CODE_INVALID"
        assert r.json()["errors"]["attempts_left"] == left
    r = await _login(client, user.email, _wrong(code), ip="198.51.100.9")
    assert r.json()["error_code"] == "CODE_LOCKED"
    r = await _login(client, user.email, code, ip="198.51.100.10")
    assert r.status_code == 400 and r.json()["error_code"] == "CODE_LOCKED"
    assert await session.scalar(select(func.count()).select_from(SignInAttempts).where(
        SignInAttempts.identifier == user.email, SignInAttempts.result == "wrong_code")) == 6  # the try on the dead code too


async def test_a_known_account_signs_in_and_an_unverified_password_is_taken_back(client, session, mail, make_user):
    google = await make_user(email=f"b19-g-{uuid.uuid4().hex[:6]}@example.com")
    google.provider = SigninProviders.google
    squatter = await make_user(email=f"b19-p-{uuid.uuid4().hex[:6]}@example.com")
    squatter.provider = SigninProviders.email
    await session.commit()
    before = await session.scalar(select(func.count()).select_from(Users))

    await _ask(client, google.email)
    r = await _login(client, google.email.upper(), _code(mail, google.email))
    assert r.status_code == 200, r.text

    await _ask(client, squatter.email)
    r = await _login(client, squatter.email, _code(mail, squatter.email))
    assert r.status_code == 200, r.text
    await session.refresh(squatter)
    # Whoever set that password never showed the address was theirs.
    assert squatter.password is None and squatter.email_verified_at is not None
    assert await session.scalar(select(func.count()).select_from(Users)) == before


async def test_a_suspended_account_is_refused(client, session, mail, make_user):
    user = await make_user(email=f"b19-s-{uuid.uuid4().hex[:6]}@example.com")
    user.provider = SigninProviders.google
    user.is_active = False
    await session.commit()
    await _ask(client, user.email)
    r = await _login(client, user.email, _code(mail, user.email))
    assert r.status_code == 403 and r.json()["error_code"] == "ACCOUNT_SUSPENDED"


# ─── The follower digest ─────────────────────────────────────────────────


IST_10AM = datetime(2026, 12, 12, 4, 30, tzinfo=timezone.utc)  # 10:00 in India


async def _follow(session, user, club, **flags):
    session.add(ClubUsersLink(club_id=club.id, user_id=user.id, is_following=True, **flags))
    await session.flush()


@pytest.fixture
async def followers(session, make_club, make_event, make_user, make_registration):
    a_owner, a = await make_club(name="B19 Alpha", email=f"b19a-{uuid.uuid4().hex[:6]}@example.com")
    b_owner, b = await make_club(name="B19 Beta", email=f"b19b-{uuid.uuid4().hex[:6]}@example.com")
    now = IST_10AM
    fresh = now - timedelta(hours=3)
    ev = {
        "a1": await make_event(club=a, created_by=a_owner, name="Alpha Talks", event_datetime=now + timedelta(days=3), published_at=fresh),
        "a2": await make_event(club=a, created_by=a_owner, name="Alpha Online", event_datetime=now + timedelta(days=4), published_at=fresh, is_online=True),
        "b1": await make_event(club=b, created_by=b_owner, name="Beta Jam", event_datetime=now + timedelta(days=5), published_at=fresh, location_name="Hall 2"),
        # Not listed: published before the window, already started, hidden.
        "old": await make_event(club=a, created_by=a_owner, name="Alpha Old", event_datetime=now + timedelta(days=2), published_at=now - timedelta(days=3)),
        "past": await make_event(club=a, created_by=a_owner, name="Alpha Past", event_datetime=now - timedelta(hours=1), published_at=fresh),
        "hidden": await make_event(club=b, created_by=b_owner, name="Beta Hidden", event_datetime=now + timedelta(days=5), published_at=fresh, hidden_from_discovery=True),
    }
    people = {}
    for key in ("both", "alpha", "out", "unverified", "registered"):
        u = await make_user(email=f"b19-{key}-{uuid.uuid4().hex[:6]}@example.com")
        u.full_name = f"{key.title()} Person"
        u.provider = SigninProviders.google if key != "unverified" else SigninProviders.email
        people[key] = u
    await _follow(session, people["both"], a)
    await _follow(session, people["both"], b)
    await _follow(session, people["alpha"], a)
    await _follow(session, people["alpha"], b, is_muted=True)
    await _follow(session, people["out"], a)
    await _follow(session, people["out"], b)
    await _follow(session, people["unverified"], a)
    await _follow(session, people["registered"], a)
    await make_registration(event=ev["a1"], user=people["registered"])
    # "out" unsubscribed from Beta.
    await optouts.unsubscribe(session, b.id, optouts.email_hash(people["out"].email), source="link")
    await session.commit()
    return {"a": a, "b": b, "ev": ev, "p": people, "now": now}


def _to(mail, user) -> list[dict]:
    return [m for m in mail if m["recipients"] == [user.email]]


async def test_one_digest_a_person_across_their_clubs_once_a_day(client, session, mail, followers):
    w, p, ev = followers, followers["p"], followers["ev"]
    # Before 09:00 in India: nothing.
    assert await digest.plan_if_due(session, w["now"] - timedelta(hours=2)) is None
    run = await digest.plan_if_due(session, w["now"])
    assert run and run["day"] == "2026-12-12"
    await jobs.settle()

    both = _to(mail, p["both"])
    assert len(both) == 1
    m = both[0]
    assert m["subject"] == "3 new events from clubs you follow"
    for name in ("Alpha Talks", "Alpha Online", "Beta Jam", "B19 Alpha", "B19 Beta"):
        assert name in m["text"]
    for name in ("Alpha Old", "Alpha Past", "Beta Hidden"):
        assert name not in m["text"]
    # Marketing: a link per club, and the one-click header for the email.
    assert m["text"].count("/api/v1/unsubscribe/club?") == 2
    assert m["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert "/api/v1/unsubscribe/digest?" in m["headers"]["List-Unsubscribe"]
    assert m["idempotency_key"] == f"follower-digest:{p['both'].id}:2026-12-12"
    assert p["both"].email not in m["headers"]["List-Unsubscribe"]

    # Muted Beta: Alpha only.
    alpha = _to(mail, p["alpha"])
    assert len(alpha) == 1 and alpha[0]["subject"] == "2 new events from B19 Alpha" and "Beta Jam" not in alpha[0]["text"]
    # Unsubscribed from Beta: Alpha only.
    out = _to(mail, p["out"])
    assert len(out) == 1 and "Beta Jam" not in out[0]["text"]
    # Never verified their address: nothing.
    assert _to(mail, p["unverified"]) == []
    # Registered for Alpha Talks: only Alpha Online.
    reg = _to(mail, p["registered"])
    assert len(reg) == 1 and reg[0]["subject"] == "New from B19 Alpha: Alpha Online"

    # Again the same day, or the page's job again (a retry): nothing more.
    sent = len(mail)
    assert await digest.plan_if_due(session, w["now"] + timedelta(hours=5)) is None
    page = {"day": run["day"], "since": run["since"], "until": run["until"], "user_ids": [u.id for u in p.values()]}
    assert await digest.run_page(session, page) == {"written": 0, "sent": 0, "failed": 0}
    assert len(mail) == sent
    rows = (await session.scalars(select(FollowerDigests).where(FollowerDigests.user_id == p["both"].id))).all()
    assert len(rows) == 1 and rows[0].status == "sent"

    # The next day: nothing new since their last digest, so nothing.
    assert await digest.plan_if_due(session, w["now"] + timedelta(days=1)) is not None
    await jobs.settle()
    assert len(mail) == sent


async def test_the_digest_one_click_unsubscribes_from_each_of_its_clubs(client, session, mail, followers):
    w, p = followers, followers["p"]
    await digest.plan_if_due(session, w["now"])
    await jobs.settle()
    link = _to(mail, p["both"])[0]["headers"]["List-Unsubscribe"].strip("<>")
    u = urlparse(link)
    path = f"{u.path}?{u.query}"
    page = await client.get(path)
    assert page.status_code == 200 and "Stop emails from B19 Alpha and B19 Beta?" in page.text
    h = optouts.email_hash(p["both"].email)
    assert not await session.scalar(select(ClubEmailOptOuts.id).where(ClubEmailOptOuts.email_hash == h))
    done = await client.post(path, content="List-Unsubscribe=One-Click", headers={"content-type": "application/x-www-form-urlencoded"})
    assert done.status_code == 200 and "unsubscribed" in done.text
    clubs = set((await session.scalars(select(ClubEmailOptOuts.club_id).where(ClubEmailOptOuts.email_hash == h))).all())
    assert clubs == {w["a"].id, w["b"].id}
    # An altered link does nothing.
    bad = await client.post(path.replace(f"h={h}", "h=" + optouts.email_hash("x@example.com")))
    assert "copied only in part" in bad.text
    undone = await client.post(f"{u.path}/undo?{u.query}")
    assert "subscribed again" in undone.text
    assert not await session.scalar(select(ClubEmailOptOuts.id).where(ClubEmailOptOuts.email_hash == h))


async def test_a_registrant_of_the_event_is_not_sent_it_but_their_other_clubs_news_still_comes(session, mail, followers, make_registration):
    """The digest's audience is followers who are not registrants of the event."""
    w, p, ev = followers, followers["p"], followers["ev"]
    await make_registration(event=ev["b1"], user=p["both"])
    await session.commit()
    await digest.plan_if_due(session, w["now"])
    await jobs.settle()
    m = _to(mail, p["both"])[0]
    assert "Beta Jam" not in m["text"] and m["subject"] == "2 new events from B19 Alpha"
    assert await session.scalar(select(func.count()).select_from(EventRegistrationsLink).where(EventRegistrationsLink.user_id == p["both"].id)) == 1
