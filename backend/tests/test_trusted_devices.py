"""Trust this computer for 30 days (admin O4).

The cookie skips the two-factor code step only: the password is always asked,
the cookie is bound to one account, and a password change, a two-factor reset,
a revoke or 30 days end it.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.api.auth import trusted_devices as trusted
from app.api.auth.trusted_devices import AdminTrustedDevices
from tests.conftest import auth_header
from tests.test_two_factor import enrol, next_code

PASSWORD = "Password123!"


async def _admin_with_2fa(client, make_admin, mint_token, session, email):
    from app.core.auth.authentication import get_password_hash

    admin = await make_admin(email=email)
    admin.password = get_password_hash(PASSWORD)
    await session.flush()
    secret = await enrol(client, await mint_token(admin))
    return admin, secret


async def _sign_in(client, email, password=PASSWORD, **extra):
    return await client.post("/api/v1/auth/token", data={"username": email, "password": password, **extra})


async def _trust(client, email, secret):
    client.cookies.clear()
    response = await _sign_in(client, email, totp_code=next_code(secret), trust_device="true")
    assert response.status_code == 200, response.text
    cookie = response.cookies.get(trusted.COOKIE_NAME)
    assert cookie
    header = ";".join(response.headers.get_list("set-cookie")).lower()
    assert "httponly" in header and "samesite=strict" in header and "path=/api/v1/auth" in header
    client.cookies.clear()
    return cookie


def _with(client, cookie):
    client.cookies.clear()
    client.cookies.set(trusted.COOKIE_NAME, cookie)


@pytest.mark.asyncio
async def test_a_trusted_computer_skips_the_code_but_not_the_password(client, make_admin, mint_token, session):
    admin, secret = await _admin_with_2fa(client, make_admin, mint_token, session, "trust1@example.com")
    cookie = await _trust(client, "trust1@example.com", secret)

    row = await session.scalar(select(AdminTrustedDevices).where(AdminTrustedDevices.user_id == admin.id))
    assert row is not None and row.token_hash != cookie.split(".")[1]  # only a hash is stored
    assert row.expires_at - row.created_at == timedelta(days=30)

    _with(client, cookie)
    ok = await _sign_in(client, "trust1@example.com")
    assert ok.status_code == 200, ok.text

    _with(client, cookie)
    wrong = await _sign_in(client, "trust1@example.com", password="Wrong-password-1")
    assert wrong.status_code == 401

    client.cookies.clear()
    asked = await _sign_in(client, "trust1@example.com")
    assert asked.json()["error_code"] == "TOTP_REQUIRED"


@pytest.mark.asyncio
async def test_no_cookie_without_opting_in(client, make_admin, mint_token, session):
    _, secret = await _admin_with_2fa(client, make_admin, mint_token, session, "trust2@example.com")
    client.cookies.clear()
    response = await _sign_in(client, "trust2@example.com", totp_code=next_code(secret))
    assert response.status_code == 200
    assert trusted.COOKIE_NAME not in response.cookies


@pytest.mark.asyncio
async def test_the_cookie_is_bound_to_its_account_and_cannot_be_edited(client, make_admin, mint_token, session):
    _, secret_a = await _admin_with_2fa(client, make_admin, mint_token, session, "trust3a@example.com")
    await _admin_with_2fa(client, make_admin, mint_token, session, "trust3b@example.com")
    cookie = await _trust(client, "trust3a@example.com", secret_a)

    _with(client, cookie)
    other = await _sign_in(client, "trust3b@example.com")
    assert other.json()["error_code"] == "TOTP_REQUIRED"

    device_id, token, sig = cookie.split(".")
    _with(client, f"{device_id}.{token}x.{sig}")
    edited = await _sign_in(client, "trust3a@example.com")
    assert edited.json()["error_code"] == "TOTP_REQUIRED"


@pytest.mark.asyncio
async def test_expired_after_30_days(client, make_admin, mint_token, session):
    admin, secret = await _admin_with_2fa(client, make_admin, mint_token, session, "trust4@example.com")
    cookie = await _trust(client, "trust4@example.com", secret)
    row = await session.scalar(select(AdminTrustedDevices).where(AdminTrustedDevices.user_id == admin.id))
    row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    await session.commit()
    _with(client, cookie)
    response = await _sign_in(client, "trust4@example.com")
    assert response.json()["error_code"] == "TOTP_REQUIRED"


@pytest.mark.asyncio
async def test_list_and_revoke_from_my_security(client, make_admin, mint_token, session):
    admin, secret = await _admin_with_2fa(client, make_admin, mint_token, session, "trust5@example.com")
    cookie = await _trust(client, "trust5@example.com", secret)
    token = await mint_token(admin)

    _with(client, cookie)
    listed = await client.get("/api/v1/auth/security/trusted-devices", headers=auth_header(token))
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert len(items) == 1 and items[0]["this_device"] is True
    assert {"created_at", "last_used_at", "user_agent", "expires_at"} <= set(items[0])

    gone = await client.delete(f"/api/v1/auth/security/trusted-devices/{items[0]['id']}", headers=auth_header(token))
    assert gone.status_code == 200, gone.text
    again = await client.delete(f"/api/v1/auth/security/trusted-devices/{items[0]['id']}", headers=auth_header(token))
    assert again.status_code == 404

    _with(client, cookie)
    response = await _sign_in(client, "trust5@example.com")
    assert response.json()["error_code"] == "TOTP_REQUIRED"

    from app.api.audit.models import AdminAuditLogs

    actions = set((await session.scalars(select(AdminAuditLogs.action).where(AdminAuditLogs.actor_id == admin.id))).all())
    assert {"admin.trusted_device_added", "admin.trusted_device_revoked"} <= actions


@pytest.mark.asyncio
async def test_a_password_change_ends_every_trusted_computer(client, make_admin, mint_token, session):
    admin, secret = await _admin_with_2fa(client, make_admin, mint_token, session, "trust6@example.com")
    cookie = await _trust(client, "trust6@example.com", secret)
    client.cookies.clear()
    changed = await client.post(
        "/api/v1/auth/change-password", headers=auth_header(await mint_token(admin)),
        json={"old_password": PASSWORD, "new_password": "Another-password-2"},
    )
    assert changed.status_code == 200, changed.text
    row = await session.scalar(select(AdminTrustedDevices).where(AdminTrustedDevices.user_id == admin.id))
    await session.refresh(row)
    assert row.revoked_reason == "password_changed"
    _with(client, cookie)
    response = await _sign_in(client, "trust6@example.com", password="Another-password-2")
    assert response.json()["error_code"] == "TOTP_REQUIRED"


@pytest.mark.asyncio
async def test_a_changed_credential_ends_it_whatever_path_changed_it(client, make_admin, mint_token, session):
    """The stamp: a password set by any code path (here straight on the row)."""
    from app.core.auth.authentication import get_password_hash

    admin, secret = await _admin_with_2fa(client, make_admin, mint_token, session, "trust7@example.com")
    cookie = await _trust(client, "trust7@example.com", secret)
    admin.password = get_password_hash("Third-password-3")
    await session.commit()
    _with(client, cookie)
    response = await _sign_in(client, "trust7@example.com", password="Third-password-3")
    assert response.json()["error_code"] == "TOTP_REQUIRED"


@pytest.mark.asyncio
async def test_turning_two_factor_off_revokes_them(client, make_admin, mint_token, session):
    admin, secret = await _admin_with_2fa(client, make_admin, mint_token, session, "trust8@example.com")
    await _trust(client, "trust8@example.com", secret)
    await session.refresh(admin)
    admin.totp_last_step = None  # let the same 30 s code be used once more
    await session.commit()
    off = await client.post(
        "/api/v1/auth/2fa/disable", headers=auth_header(await mint_token(admin)), json={"code": next_code(secret)},
    )
    assert off.status_code == 200, off.text
    row = await session.scalar(select(AdminTrustedDevices).where(AdminTrustedDevices.user_id == admin.id))
    await session.refresh(row)
    assert row.revoked_reason == "two_factor_reset"
