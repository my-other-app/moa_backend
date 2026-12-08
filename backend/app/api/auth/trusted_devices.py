"""Trust this computer for 30 days (admin decision O4).

An admin who signs in with two-factor may tick "trust this computer". The
browser then gets a cookie that lets a later sign-in on it skip the code
step -- never the password (or Google): the cookie is only read after the
first factor has passed, for the account that passed it.

The cookie (httpOnly, Secure in production, SameSite=Strict, path /api/v1/auth,
30 days) holds `<id>.<token>.<sig>`:
- `id` names a row in admin_trusted_devices; `token` is 32 random bytes of
  which only the SHA-256 is stored; `sig` is an HMAC over the user id, id and
  token with the app secret, so a cookie is bound to one account and a forged
  or edited one is refused before the database is asked.
- The row keeps created / last used / user agent / address, an expiry, and a
  `credential_stamp`: a keyed hash of the account's password hash and
  two-factor secret at the time it was trusted. A password change or a
  two-factor reset changes the stamp, so every trusted computer stops working
  whichever code path made the change; the main paths also revoke the rows
  outright (revoke_all) so My security shows them gone.

Listed and revoked from My security (/auth/security/trusted-devices). Each
grant, use and revoke is in the admin audit log.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import Column, ForeignKey, Index, Integer, String, select, text, update
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel

COOKIE_NAME = "moa_trusted_device"
COOKIE_PATH = "/api/v1/auth"
TRUST_DAYS = 30
# Live trusted computers an admin may have; the oldest goes when a new one
# would pass this.
MAX_PER_USER = 10


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AdminTrustedDevices(AbstractSQLModel):
    __tablename__ = "admin_trusted_devices"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    # SHA-256 of the cookie's token, hex. The token itself is never stored.
    token_hash = Column(String(64), nullable=False, unique=True)
    # Keyed hash of the password hash + two-factor secret when it was trusted.
    credential_stamp = Column(String(64), nullable=False)
    user_agent = Column(String(255), nullable=True)
    ip_address = Column(String(45), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, default=_now, server_default=text("now()"))
    last_used_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    expires_at = Column(TZAwareDateTime(timezone=True), nullable=False)
    revoked_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    # user · password_changed · two_factor_reset · credentials_changed · replaced
    revoked_reason = Column(String(40), nullable=True)

    __table_args__ = (
        Index("ix_admin_trusted_devices_user_live", "user_id", postgresql_where=text("revoked_at IS NULL")),
        Index("ix_admin_trusted_devices_expires", "expires_at"),
    )


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _key() -> bytes:
    return hashlib.sha256(f"trusted-device|{settings.SECRET_KEY}".encode()).digest()


def _sign(user_id: int, device_id: str, token: str) -> str:
    mac = hmac.new(_key(), f"{user_id}|{device_id}|{token}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def stamp_of(user) -> str:
    material = f"{getattr(user, 'password', None) or ''}|{getattr(user, 'totp_secret', None) or ''}"
    return hmac.new(_key(), material.encode(), hashlib.sha256).hexdigest()


def is_admin(user) -> bool:
    return getattr(getattr(user, "user_type", None), "value", getattr(user, "user_type", None)) == "admin"


def _parse(cookie: str | None) -> tuple[str, str, str] | None:
    if not cookie or len(cookie) > 200:
        return None
    parts = cookie.split(".")
    if len(parts) != 3 or not all(parts):
        return None
    try:
        uuid.UUID(parts[0])
    except ValueError:
        return None
    return parts[0], parts[1], parts[2]


async def check(session: AsyncSession, request, user) -> AdminTrustedDevices | None:
    """The live trusted-device row this request's cookie names for `user`, or
    None. Call only after the first factor has passed for `user`. A row found
    stale (expired, or the credentials changed) is revoked on the way."""
    if not is_admin(user) or request is None:
        return None
    parsed = _parse(request.cookies.get(COOKIE_NAME))
    if parsed is None:
        return None
    device_id, token, sig = parsed
    if not hmac.compare_digest(sig, _sign(user.id, device_id, token)):
        return None
    row = await session.scalar(
        select(AdminTrustedDevices).where(
            AdminTrustedDevices.id == uuid.UUID(device_id), AdminTrustedDevices.user_id == user.id,
        ).with_for_update()
    )
    if row is None or row.revoked_at is not None or not hmac.compare_digest(row.token_hash, _hash(token)):
        return None
    now = _now()
    if _aware(row.expires_at) <= now:
        row.revoked_at, row.revoked_reason = now, "expired"
        return None
    if not hmac.compare_digest(row.credential_stamp, stamp_of(user)):
        row.revoked_at, row.revoked_reason = now, "credentials_changed"
        return None
    row.last_used_at = now
    from app.api.security import service as security

    row.user_agent = security.user_agent_of(request) or row.user_agent
    row.ip_address = security.client_ip(request) or row.ip_address
    return row


async def grant(session: AsyncSession, request, response, user) -> AdminTrustedDevices:
    """A new trusted computer for `user` (who has just passed both factors):
    the row, and the cookie on `response`. The caller commits."""
    from app.api.security import service as security
    from app.core import cookies

    now = _now()
    live = (await session.scalars(
        select(AdminTrustedDevices)
        .where(AdminTrustedDevices.user_id == user.id, AdminTrustedDevices.revoked_at.is_(None))
        .order_by(AdminTrustedDevices.created_at.desc())
    )).all()
    for old in live[MAX_PER_USER - 1:]:
        old.revoked_at, old.revoked_reason = now, "replaced"
    token = secrets.token_urlsafe(32)
    row = AdminTrustedDevices(
        id=uuid.uuid4(), user_id=user.id, token_hash=_hash(token), credential_stamp=stamp_of(user),
        user_agent=security.user_agent_of(request), ip_address=security.client_ip(request),
        created_at=now, last_used_at=now, expires_at=now + timedelta(days=TRUST_DAYS),
    )
    session.add(row)
    await session.flush()
    value = f"{row.id}.{token}.{_sign(user.id, str(row.id), token)}"
    response.set_cookie(
        COOKIE_NAME, value, max_age=TRUST_DAYS * 86400, path=COOKIE_PATH,
        httponly=True, secure=cookies.secure(request), samesite="strict",
    )
    return row


async def list_live(session: AsyncSession, user_id: int) -> list[AdminTrustedDevices]:
    return list((await session.scalars(
        select(AdminTrustedDevices)
        .where(
            AdminTrustedDevices.user_id == user_id, AdminTrustedDevices.revoked_at.is_(None),
            AdminTrustedDevices.expires_at > _now(),
        )
        .order_by(AdminTrustedDevices.last_used_at.desc().nulls_last(), AdminTrustedDevices.created_at.desc())
    )).all())


def current_id(request) -> str | None:
    parsed = _parse(request.cookies.get(COOKIE_NAME)) if request is not None else None
    return parsed[0] if parsed else None


async def revoke(session: AsyncSession, user_id: int, device_id: uuid.UUID, reason: str = "user") -> bool:
    result = await session.execute(
        update(AdminTrustedDevices)
        .where(
            AdminTrustedDevices.id == device_id, AdminTrustedDevices.user_id == user_id,
            AdminTrustedDevices.revoked_at.is_(None),
        )
        .values(revoked_at=_now(), revoked_reason=reason)
    )
    return bool(result.rowcount)


async def revoke_all(session: AsyncSession, user_id: int, reason: str) -> int:
    """Every live trusted computer of this account. The caller commits. Called
    on a password change and a two-factor reset (the stamp would refuse them
    anyway; this makes My security say so at once)."""
    result = await session.execute(
        update(AdminTrustedDevices)
        .where(AdminTrustedDevices.user_id == user_id, AdminTrustedDevices.revoked_at.is_(None))
        .values(revoked_at=_now(), revoked_reason=reason)
    )
    return int(result.rowcount or 0)


def as_dict(row: AdminTrustedDevices, this_id: str | None) -> dict:
    from app.api.security import service as security

    device, kind = security.parse_agent(row.user_agent)
    iso = lambda dt: _aware(dt).isoformat() if dt else None  # noqa: E731
    return {
        "id": str(row.id), "device": device, "kind": kind, "user_agent": row.user_agent,
        "ip_address": row.ip_address, "created_at": iso(row.created_at), "last_used_at": iso(row.last_used_at),
        "expires_at": iso(row.expires_at), "this_device": this_id == str(row.id),
    }
