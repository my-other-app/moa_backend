"""Admin forgot-password: a signed, single-use, 30-minute link (admin A0.5).

`POST /admin/password/forgot {email}` always answers the same 202 whether or
not the address is an admin's, so the form cannot be used to find admins. When
it is one (active, not deleted), a link goes to that address and any earlier
live link of theirs stops working.

The link carries `<id>.<secret>.<sig>`: `secret` is 32 random bytes of which
only the SHA-256 is stored; `sig` is an HMAC with the app secret over the id,
the secret, the account and its current password stamp -- so a link dies the
moment the password changes by any route, as well as when it is used (once)
or 30 minutes pass.

`GET /admin/password/reset/check?token=` says whether a link still works (no
account details); `POST /admin/password/reset {token, password}` sets a new
password (12+ characters), ends every session and trusted computer, and is
audit-logged. Two-factor is untouched: signing in still asks for the code.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html as html_mod
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import Column, ForeignKey, Index, Integer, String, func, select, text, update
from sqlalchemy.dialects.postgresql import UUID as PGUUID

from app.api.audit import service as audit
from app.api.users.models import UserTypes, Users
from app.config import settings
from app.core import jobs
from app.core.rate_limit import limiter
from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel
from app.db.core import SessionDep
from app.response import CustomHTTPException

LINK_MINUTES = 30
# Links one address can be sent in an hour; past it the form still says "sent".
PER_HOUR = 3

router = APIRouter(prefix="/admin/password", tags=["admin-accounts"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AdminPasswordResets(AbstractSQLModel):
    __tablename__ = "admin_password_resets"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    ip_address = Column(String(45), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, default=_now, server_default=text("now()"))
    expires_at = Column(TZAwareDateTime(timezone=True), nullable=False)
    used_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    revoked_at = Column(TZAwareDateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_admin_password_resets_user_created", "user_id", "created_at"),)


def _key() -> bytes:
    return hashlib.sha256(f"admin-password-reset|{settings.SECRET_KEY}".encode()).digest()


def _stamp(user) -> str:
    return hashlib.sha256((getattr(user, "password", None) or "").encode()).hexdigest()


def _sign(row_id: str, secret: str, user) -> str:
    mac = hmac.new(_key(), f"{row_id}|{secret}|{user.id}|{_stamp(user)}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def reset_link(token: str) -> str:
    return f"{settings.PUBLIC_ADMIN_URL.rstrip('/')}/reset-password?token={token}"


class ForgotIn(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)


class ResetIn(BaseModel):
    token: str = Field(..., min_length=20, max_length=300)
    password: str = Field(..., max_length=200)


SENT = {"sent": True, "minutes": LINK_MINUTES}


@router.post("/forgot", summary="Mail an admin a 30-minute link to set a new password (public)", status_code=202)
@limiter.limit("5/minute")
async def forgot(request: Request, body: ForgotIn, session: SessionDep) -> dict:
    """The same work and the same answer for any address: the lookup, the
    link and the mail all happen in a job, so neither the reply nor its
    timing says whether the address is an admin's."""
    from app.api.security import service as security

    await jobs.enqueue(session, "admin_ops.password_reset_request",
                       {"email": body.email.strip().lower()[:254], "ip": security.client_ip(request)})
    await session.commit()
    return SENT


@jobs.handler("admin_ops.password_reset_request", max_attempts=3, timeout=60.0, priority=jobs.HIGH)
async def _reset_request_job(p: dict) -> None:
    async with jobs.scope() as session:
        await make_link(session, p["email"], p.get("ip"))


async def make_link(session, email: str, ip: str | None) -> str | None:
    """For an active admin with this address: a new link (earlier live ones
    revoked), mailed. None (and nothing sent) for anyone else, or past
    PER_HOUR links in the hour. Commits."""
    admin = await session.scalar(
        select(Users).where(
            func.lower(func.btrim(Users.email)) == email, Users.user_type == UserTypes.admin,
            Users.is_deleted == False, Users.is_active == True,  # noqa: E712
        ).limit(1)
    )
    if admin is None:
        return None
    now = _now()
    recent = await session.scalar(
        select(func.count(AdminPasswordResets.id)).where(
            AdminPasswordResets.user_id == admin.id, AdminPasswordResets.created_at > now - timedelta(hours=1),
        )
    ) or 0
    if recent >= PER_HOUR:
        return None
    await session.execute(
        update(AdminPasswordResets)
        .where(AdminPasswordResets.user_id == admin.id, AdminPasswordResets.used_at.is_(None), AdminPasswordResets.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    secret = secrets.token_urlsafe(32)
    row = AdminPasswordResets(
        id=uuid.uuid4(), user_id=admin.id, token_hash=_hash(secret), ip_address=(ip or None),
        created_at=now, expires_at=now + timedelta(minutes=LINK_MINUTES),
    )
    session.add(row)
    await session.flush()
    token = f"{row.id}.{secret}.{_sign(str(row.id), secret, admin)}"
    await jobs.enqueue(session, "admin_ops.password_reset_email", {"to": admin.email, "name": admin.full_name, "link": reset_link(token)})
    await audit.record(session, actor=admin, action="admin.password_reset_requested", entity_type="user", entity_id=admin.id,
                       summary="Asked for a link to set a new password", details={"ip": ip})
    await session.commit()
    return token


async def _row_for(session, token: str, *, lock: bool = False):
    """(row, admin) for a link that still works, else 410 LINK_INVALID. One
    answer for every failure: which part failed is not said."""
    invalid = CustomHTTPException(status.HTTP_410_GONE, message="This link has expired or was already used. Ask for a new one.", error_code="LINK_INVALID")
    parts = (token or "").split(".")
    if len(parts) != 3:
        raise invalid
    row_id, secret, sig = parts
    try:
        rid = uuid.UUID(row_id)
    except ValueError:
        raise invalid
    query = select(AdminPasswordResets).where(AdminPasswordResets.id == rid)
    row = await session.scalar(query.with_for_update() if lock else query)
    if row is None or row.used_at is not None or row.revoked_at is not None:
        raise invalid
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    if expires <= _now() or not hmac.compare_digest(row.token_hash, _hash(secret)):
        raise invalid
    admin = await session.scalar(
        select(Users).where(Users.id == row.user_id, Users.is_deleted == False, Users.is_active == True)  # noqa: E712
    )
    if admin is None or getattr(admin.user_type, "value", admin.user_type) != UserTypes.admin.value:
        raise invalid
    if not hmac.compare_digest(sig, _sign(row_id, secret, admin)):
        raise invalid
    return row, admin


@router.get("/reset/check", summary="Whether a set-password link still works (public)")
@limiter.limit("20/minute")
async def check(request: Request, token: str, session: SessionDep) -> dict:
    row, _ = await _row_for(session, token)
    return {"valid": True, "expires_at": row.expires_at.isoformat()}


@router.post("/reset", summary="Set a new admin password from the emailed link (public)")
@limiter.limit("10/minute")
async def reset(request: Request, body: ResetIn, session: SessionDep) -> dict:
    from app.api.auth import trusted_devices as trusted
    from app.api.auth.sessions import UserSessions
    from app.core.auth.authentication import get_password_hash_async
    from app.core.auth.password_policy import ensure_strong_enough

    row, admin = await _row_for(session, body.token, lock=True)
    ensure_strong_enough(admin, body.password)
    now = _now()
    row.used_at = now
    admin.password = await get_password_hash_async(body.password)
    admin.token_version = (admin.token_version or 0) + 1
    await session.execute(
        update(UserSessions).where(UserSessions.user_id == admin.id, UserSessions.revoked == False)  # noqa: E712
        .values(revoked=True).execution_options(synchronize_session=False)
    )
    await trusted.revoke_all(session, admin.id, "password_changed")
    await audit.record(session, actor=admin, action="admin.password_reset", entity_type="user", entity_id=admin.id,
                       summary="Set a new password from an emailed link", request=request)
    await session.commit()
    return {"reset": True}


@jobs.handler("admin_ops.password_reset_email", max_attempts=4, timeout=60.0, priority=jobs.HIGH)
async def _reset_email_job(p: dict) -> None:
    import asyncio

    await asyncio.to_thread(send_reset_email, p)


def send_reset_email(p: dict) -> None:
    from app.core.email import email as email_mod

    name = p.get("name") or "there"
    link = p["link"]
    text_body = (
        f"Hi {name},\n\nSomeone asked to set a new password for your MyOtherApp admin account.\n\n{link}\n\n"
        f"The link works once, for {LINK_MINUTES} minutes. If it wasn't you, ignore this email: nothing changes.\n"
    )
    safe = html_mod.escape
    html = (
        f"<p>Hi {safe(name)},</p><p>Someone asked to set a new password for your MyOtherApp admin account.</p>"
        f"<p><a href=\"{safe(link)}\">Set a new password</a></p>"
        f"<p>The link works once, for {LINK_MINUTES} minutes. If it wasn't you, ignore this email: nothing changes.</p>"
    )
    email_mod.send_email(recipients=[p["to"]], subject="Set a new MyOtherApp admin password", text=text_body, html=html,
                         check_suppression=False)
