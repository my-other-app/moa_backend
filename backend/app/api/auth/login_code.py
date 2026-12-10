"""Signing in with a code sent by email: no password (batch 19).

POST /auth/email/login-code {email} -> 204, always, at once. After the
response a six-digit code goes to the address, whether or not it has an
account: typing it back signs in, or makes the account (the website's
"Sign in to register: no password, we email you a code").

POST /auth/email/login {email, code} -> the same tokens as /auth/token.

The machinery is the forgotten password's (password_reset.py), on its own
table rows:
- the codes live in `password_reset_codes`, under a key of their own (an
  HMAC of the address with a "email-login" prefix), so a sign-in code never
  resets a password nor the other way round, and neither lane's limits eat
  the other's;
- only keyed hashes of the address and the code are kept;
- a code lives ten minutes and five wrong tries; the fifth kills it; a new
  one replaces any before it;
- at most one a minute and ten a day per address (silently: the answer is
  204 either way), and the routes are limited per caller address too.

Nothing tells anyone whether an address has an account: the answer to the
ask is the same and the work happens after it; every address gets a real
code (an unknown one may sign up with it).

On a right code the account is found as Google sign-in finds it: the live
app account with the address. None: one is made (provider email, no
password, the address verified by the code). One that nobody verified, with
a password: the code proves the mailbox the way Google does, so the password
goes and its sessions end (verification.claim_for_provider). Then the door
of /auth/token: suspended accounts refused, two-factor asked for, guests
under the address folded in (users.service.merge_guest_into_user), the
session, the record on the Security page, the new-device mail.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from starlette.concurrency import run_in_threadpool

from app.api.auth import password_reset, verification
from app.api.auth.password_reset import PasswordResetCodes
from app.api.users.models import UserTypes, Users
from app.config import settings
from app.core.email import plain
from app.db import lock_keys

logger = logging.getLogger(__name__)

CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = verification.MAX_ATTEMPTS
DAY = verification.DAY
EMAIL_MAX = password_reset.EMAIL_MAX
METHOD = "email_code"

normalise = password_reset.normalise


def address_key(email: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"email-login-address:{normalise(email)}".encode(), hashlib.sha256).hexdigest()


def code_hash(email: str, code: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"email-login:{normalise(email)}:{code}".encode(), hashlib.sha256).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def valid_address(address: str) -> bool:
    return bool(address) and len(address) <= EMAIL_MAX and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address) is not None


async def find_account(session, email: str) -> Users | None:
    """The live app account at the address, as Google sign-in finds it (case aside)."""
    from app.api.users.service import same_email

    address = normalise(email)
    return await session.scalar(
        select(Users).where(same_email(Users.email, address), Users.user_type == UserTypes.app_user, Users.is_deleted == False)  # noqa: E712
        .order_by((func.lower(Users.email) == Users.email).desc(), Users.id).limit(1)
    )


# ─── Asking for a code ──────────────────────────────────────────────────


async def issue(session, email: str) -> tuple[Users | None, str | None]:
    """A new code for the address, replacing any before it: (the account or
    None, the code). (None, None) when the address asked too recently or too
    often today (nothing written). Committed."""
    address = normalise(email)
    key = address_key(address)
    await session.execute(select(func.pg_advisory_xact_lock(lock_keys.PASSWORD_RESET, password_reset._lock_id(key))))
    now = _now()
    sent = [verification._aware(t) for t in await session.scalars(
        select(PasswordResetCodes.sent_at)
        .where(PasswordResetCodes.email_key == key, PasswordResetCodes.sent_at > now - DAY)
        .order_by(PasswordResetCodes.sent_at.desc())
    )]
    if verification._wait(sent, now) is not None:
        await session.commit()
        return None, None
    await session.execute(
        update(PasswordResetCodes).where(PasswordResetCodes.email_key == key, PasswordResetCodes.closed_at.is_(None))
        .values(closed_at=now).execution_options(synchronize_session=False)
    )
    account = await find_account(session, address)
    code = verification.new_code()
    session.add(PasswordResetCodes(
        email_key=key, user_id=account.id if account is not None else None, code_hash=code_hash(address, code),
        sent_at=now, expires_at=now + CODE_TTL, attempts=0,
    ))
    await session.commit()
    return account, code


async def request_code(email: str) -> None:
    """After the 204: the code, and its mail. Never raises."""
    address = normalise(email)
    if not valid_address(address):
        return
    try:
        async with password_reset.session_scope() as session:
            account, code = await issue(session, address)
            name = account.full_name if account is not None else None
        if code:
            await run_in_threadpool(send_code_email, address, code=code, name=name, new=account is None)
    except Exception:  # noqa: BLE001
        logger.warning("could not issue a sign-in code", exc_info=True)


def compose(code: str, *, name: str | None = None, new: bool = False) -> dict:
    """{subject, text, html} of the code's mail."""
    brand = plain.brand()
    minutes = int(CODE_TTL.total_seconds() // 60)
    first = (name or "").strip().split(" ")[0]
    paragraphs = [
        f"Hi {first}," if first else "Hi,",
        f"Your {brand} sign-in code is:",
        code,
        (f"Type it where you asked for it to sign in. It expires in {minutes} minutes."
         if not new else f"Type it where you asked for it to sign in. We'll make your {brand} account with this address. It expires in {minutes} minutes."),
    ]
    footer = "If this wasn't you, ignore this email: nobody can sign in without this code."
    return {"subject": f"{code} is your {brand} sign-in code", "text": plain.text(paragraphs, footer=footer), "html": plain.render(paragraphs, footer=footer)}


def send_code_email(to: str, *, code: str, name: str | None = None, new: bool = False) -> None:
    from app.core.email import email as email_mod

    mail = compose(code, name=name, new=new)
    try:
        email_mod.send_email(recipients=[to], subject=mail["subject"], text=mail["text"], html=mail["html"])
    except Exception:
        logger.warning("sign-in code email could not be sent", exc_info=True)


# ─── Using it ───────────────────────────────────────────────────────────


async def check(session, *, email: str, code: str) -> None:
    """The code for the address, or a refusal (wrong tries committed first):
    CODE_INVALID with `attempts_left` (also for an address with no live
    code), CODE_LOCKED after the fifth wrong try, CODE_EXPIRED for an old,
    used or replaced one. On a match the code is closed (flushed)."""
    address = normalise(email)
    key = address_key(address)
    now = _now()
    row = await session.scalar(
        select(PasswordResetCodes).where(PasswordResetCodes.email_key == key)
        .order_by(PasswordResetCodes.sent_at.desc(), PasswordResetCodes.id.desc()).limit(1).with_for_update()
    )
    if row is None or verification._aware(row.sent_at) <= now - DAY:
        raise password_reset._invalid(MAX_ATTEMPTS)
    if row.attempts >= MAX_ATTEMPTS:
        raise password_reset._locked()
    if row.closed_at is not None:
        raise password_reset._expired()
    if verification._aware(row.expires_at) <= now:
        row.closed_at = now
        await session.commit()
        raise password_reset._expired()
    typed = re.sub(r"[\s-]", "", code or "")
    if not hmac.compare_digest(code_hash(address, typed), row.code_hash):
        left = await password_reset._wrong_try(session, row, now)
        raise password_reset._locked() if left == 0 else password_reset._invalid(left)
    row.closed_at = now
    await session.flush()


async def account_for(session, *, email: str, full_name: str | None = None, request=None) -> tuple[Users, bool]:
    """After a right code: the app account at the address, made when there is
    none (True). Flushed; the caller signs in and commits."""
    from app.api.audit import service as audit
    from app.api.users.service import create_user

    address = normalise(email)
    user = await find_account(session, address)
    if user is not None:
        # The code proves the mailbox, as Google does: an unverified password
        # account under it is taken back from whoever set the password.
        await verification.claim_for_provider(session, user, method=METHOD)
        return user, False
    name = (full_name or "").strip() or address.split("@")[0][:100]
    user = await create_user(session=session, full_name=name, email=address, phone=None, password=None,
                             user_type=UserTypes.app_user, provider="email", passwordless=True)
    user.email_verified_at = _now()
    await session.flush()
    await audit.record(
        session, actor=user, action="auth.email_code_signup", entity_type="user", entity_id=user.id,
        summary="Made an account by signing in with an email code", details={"method": METHOD}, request=request,
    )
    return user, True
