"""'Lost both' (O5): another owner turns an admin's two-factor off, and My security's dates."""
import pytest
from sqlalchemy import select

from app.api.auth.sessions import UserSessions
from app.api.auth.trusted_devices import AdminTrustedDevices
from app.api.users.models import AdminRoles
from tests.conftest import auth_header
from tests.test_trusted_devices import PASSWORD, _admin_with_2fa, _trust
from tests.test_two_factor import next_code

URL = "/api/v1/admin/admins/{}/reset-two-factor"
REASON = "Lost phone and backup codes; checked on a video call"


async def _fresh(session, user):
    await session.refresh(user)
    user.totp_last_step = None  # the next code may be used again in this test
    await session.commit()


@pytest.mark.asyncio
async def test_another_owner_resets_with_a_fresh_code(client, make_admin, mint_token, session):
    owner, owner_secret = await _admin_with_2fa(client, make_admin, mint_token, session, "lb-owner@example.com")
    target, target_secret = await _admin_with_2fa(client, make_admin, mint_token, session, "lb-target@example.com")
    await _trust(client, "lb-target@example.com", target_secret)
    await _fresh(session, owner)
    h = auth_header(await mint_token(owner))

    no_reason = await client.post(URL.format(target.id), headers=h, json={"reason": "x", "code": next_code(owner_secret)})
    assert no_reason.status_code == 422
    bad = await client.post(URL.format(target.id), headers=h, json={"reason": REASON, "code": "000000"})
    assert bad.status_code == 403 and bad.json()["error_code"] == "STEP_UP_INVALID"

    ok = await client.post(URL.format(target.id), headers=h, json={"reason": REASON, "code": next_code(owner_secret)})
    assert ok.status_code == 200, ok.text
    assert ok.json()["must_set_up_two_factor"] is True

    await session.refresh(target)
    assert target.totp_enabled is False and target.totp_secret is None and target.totp_reset_at is not None
    assert target.totp_enabled_at is None
    live = (await session.scalars(select(UserSessions).where(UserSessions.user_id == target.id, UserSessions.revoked == False))).all()  # noqa: E712
    assert live == []
    rows = (await session.scalars(select(AdminTrustedDevices).where(AdminTrustedDevices.user_id == target.id))).all()
    assert rows and all(r.revoked_at is not None for r in rows)

    from app.api.audit.models import AdminAuditLogs

    entry = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "admin.two_factor_reset"))
    assert entry is not None and entry.details["reason"] == REASON

    # Signs in with the password, then every admin route asks for two-factor first.
    client.cookies.clear()
    signed = await client.post("/api/v1/auth/token", data={"username": "lb-target@example.com", "password": PASSWORD})
    assert signed.status_code == 200, signed.text
    token = signed.json()["access_token"]
    blocked = await client.get("/api/v1/clubs/admin/list", headers=auth_header(token))
    assert blocked.status_code == 403, blocked.text
    me = await client.get("/api/v1/admin/ops/me", headers=auth_header(token))
    assert me.json()["two_factor"]["blocked"] is True


@pytest.mark.asyncio
async def test_not_yourself_not_without_your_own_two_factor_and_owners_only(client, make_admin, mint_token, session):
    owner, owner_secret = await _admin_with_2fa(client, make_admin, mint_token, session, "lb-self@example.com")
    target = await make_admin(email="lb-t2@example.com")
    h = auth_header(await mint_token(owner))
    me = await client.post(URL.format(owner.id), headers=h, json={"reason": REASON, "code": next_code(owner_secret)})
    assert me.status_code == 409 and me.json()["error_code"] == "CANNOT_RESET_SELF"

    no_2fa = await make_admin(email="lb-no2fa@example.com")
    refused = await client.post(URL.format(target.id), headers=auth_header(await mint_token(no_2fa)), json={"reason": REASON, "code": "123456"})
    assert refused.status_code == 403 and refused.json()["error_code"] == "STEP_UP_REQUIRED"

    support = await make_admin(email="lb-support@example.com", role=AdminRoles.support)
    denied = await client.post(URL.format(target.id), headers=auth_header(await mint_token(support)), json={"reason": REASON, "code": "123456"})
    assert denied.status_code == 403 and denied.json()["error_code"] == "INSUFFICIENT_ADMIN_ROLE"


@pytest.mark.asyncio
async def test_my_security_shows_the_dates(client, make_admin, mint_token, session):
    admin, _ = await _admin_with_2fa(client, make_admin, mint_token, session, "lb-dates@example.com")
    await session.refresh(admin)
    assert admin.totp_enabled_at is not None and admin.password_changed_at is not None
    h = auth_header(await mint_token(admin))
    overview = (await client.get("/api/v1/auth/security/overview", headers=h)).json()
    assert overview["two_factor_enabled_at"] and overview["password_changed_at"]
    assert overview["two_factor"]["two_factor_enabled_at"]
    status = (await client.get("/api/v1/auth/2fa", headers=h)).json()
    assert status["two_factor_enabled_at"] and status["password_changed_at"]
