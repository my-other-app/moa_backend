"""Admin forgot-password (A0.5) and the invite's names (f)."""
import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.api.admin_ops import admins as admins_mod
from app.api.admin_ops import password_reset as reset_mod
from app.api.admin_ops.password_reset import AdminPasswordResets
from app.api.auth.sessions import UserSessions
from tests.conftest import auth_header

API = "/api/v1/admin/password"
NEW = "A-new-password-12"


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(reset_mod, "send_reset_email", lambda p: sent.append(p))
    monkeypatch.setattr(admins_mod, "send_invite_email", lambda p: sent.append(p))
    return sent


def _token(mail) -> str:
    return re.search(r"token=([\w.\-]+)", mail["link"]).group(1)


async def _settle():
    from app.core import jobs

    await jobs.settle()


async def _ask(client, email):
    response = await client.post(f"{API}/forgot", json={"email": email})
    assert response.status_code == 202, response.text
    await _settle()
    return response.json()


@pytest.mark.asyncio
async def test_the_same_answer_for_anyone_and_a_link_only_for_an_admin(client, make_admin, make_user, mails):
    await make_admin(email="fp-admin@example.com")
    await make_user(email="fp-app@example.com")
    answers = [await _ask(client, e) for e in ("fp-admin@example.com", "fp-app@example.com", "nobody@example.com")]
    assert answers[0] == answers[1] == answers[2] == {"sent": True, "minutes": 30}
    assert [m["to"] for m in mails] == ["fp-admin@example.com"]
    assert mails[0]["link"].startswith("https://main-portal.myotherapp.in/reset-password?token=")


@pytest.mark.asyncio
async def test_the_link_sets_a_password_once_and_ends_every_session(client, session, make_admin, mint_token, mails):
    admin = await make_admin(email="fp-once@example.com")
    await mint_token(admin)
    session.add(UserSessions(user_id=admin.id))
    await session.commit()
    await _ask(client, "fp-once@example.com")
    token = _token(mails[-1])

    assert (await client.get(f"{API}/reset/check", params={"token": token})).json()["valid"] is True
    short = await client.post(f"{API}/reset", json={"token": token, "password": "Short-pw-1"})
    assert short.status_code == 422 and short.json()["error_code"] == "WEAK_PASSWORD"
    ok = await client.post(f"{API}/reset", json={"token": token, "password": NEW})
    assert ok.status_code == 200, ok.text
    again = await client.post(f"{API}/reset", json={"token": token, "password": NEW + "x"})
    assert again.status_code == 410 and again.json()["error_code"] == "LINK_INVALID"

    live = (await session.scalars(select(UserSessions).where(UserSessions.user_id == admin.id, UserSessions.revoked == False))).all()  # noqa: E712
    assert live == []
    signed = await client.post("/api/v1/auth/token", data={"username": "fp-once@example.com", "password": NEW})
    assert signed.status_code == 200, signed.text


@pytest.mark.asyncio
async def test_expired_edited_and_superseded_links_fail(client, session, make_admin, mails):
    admin = await make_admin(email="fp-old@example.com")
    await _ask(client, "fp-old@example.com")
    first = _token(mails[-1])
    await _ask(client, "fp-old@example.com")
    second = _token(mails[-1])
    assert (await client.get(f"{API}/reset/check", params={"token": first})).status_code == 410  # replaced

    row_id, secret, sig = second.split(".")
    edited = await client.get(f"{API}/reset/check", params={"token": f"{row_id}.{secret}x.{sig}"})
    assert edited.status_code == 410

    row = await session.scalar(select(AdminPasswordResets).where(AdminPasswordResets.user_id == admin.id, AdminPasswordResets.revoked_at.is_(None)))
    row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    await session.commit()
    assert (await client.get(f"{API}/reset/check", params={"token": second})).status_code == 410


@pytest.mark.asyncio
async def test_a_changed_password_kills_an_outstanding_link(client, session, make_admin, mails):
    from app.core.auth.authentication import get_password_hash

    admin = await make_admin(email="fp-changed@example.com")
    await _ask(client, "fp-changed@example.com")
    token = _token(mails[-1])
    admin.password = get_password_hash("Changed-elsewhere-1")
    await session.commit()
    assert (await client.get(f"{API}/reset/check", params={"token": token})).status_code == 410


@pytest.mark.asyncio
async def test_at_most_three_links_an_hour(client, make_admin, mails):
    await make_admin(email="fp-many@example.com")
    for _ in range(5):
        await _ask(client, "fp-many@example.com")
    assert len(mails) == 3


@pytest.mark.asyncio
async def test_the_invite_names_its_inviter_and_takes_the_invitees_name(client, session, make_admin, mint_token, mails):
    owner = await make_admin(email="fp-inviter@example.com")
    owner.full_name = "Asha Owner"
    await session.commit()
    made = await client.post("/api/v1/admin/admins/invite", headers=auth_header(await mint_token(owner)),
                             json={"email": "fp-invitee@example.com", "full_name": "Typed By Asha", "role": "support"})
    assert made.status_code == 201, made.text
    await _settle()
    token = re.search(r"token=([\w-]+)", mails[-1]["link"]).group(1)
    check = (await client.get("/api/v1/admin/invites/check", params={"token": token})).json()
    assert check["invited_by_name"] == "Asha Owner"
    accepted = await client.post("/api/v1/admin/invites/accept", json={"token": token, "password": NEW, "full_name": "Ravi Kumar"})
    assert accepted.status_code == 200, accepted.text
    from app.api.users.models import Users

    person = await session.scalar(select(Users).where(Users.email == "fp-invitee@example.com"))
    await session.refresh(person)
    assert person.full_name == "Ravi Kumar"
