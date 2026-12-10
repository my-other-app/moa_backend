"""Cloudflare Turnstile, checked on the server (batch 21, owner decision 11 Dec).

The website shows the Turnstile widget before it asks for a sign-in code
(POST /auth/email/login-code) and sends the widget's token as
`turnstile_token`. Here the token goes to Cloudflare's siteverify with the
secret key; a token is good once and for five minutes.

- TURNSTILE_SECRET_KEY empty: the check is off, so the route works before
  the owner makes the widget. That is logged once per process.
- No token, or Cloudflare says no: refused (400 CAPTCHA_REQUIRED /
  CAPTCHA_FAILED).
- Cloudflare not answering (timeout, 5xx, a broken body): let through and
  logged. A Cloudflare outage must not stop every sign-in; the per-address
  and per-caller limits still hold.
"""
import logging
from typing import Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TIMEOUT_SECONDS = 5.0

REQUIRED = "CAPTCHA_REQUIRED"
FAILED = "CAPTCHA_FAILED"

_off_logged = False


def enabled() -> bool:
    return bool((settings.TURNSTILE_SECRET_KEY or "").strip())


async def _siteverify(secret: str, token: str, remote_ip: Optional[str]) -> dict:
    data = {"secret": secret, "response": token}
    if remote_ip:
        data["remoteip"] = remote_ip
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
        res = await client.post(SITEVERIFY_URL, data=data)
        res.raise_for_status()
        return res.json()


async def check(token: Optional[str], remote_ip: Optional[str]) -> Optional[str]:
    """None when the caller may go on; else the error code to answer with."""
    global _off_logged
    if not enabled():
        if not _off_logged:
            logger.warning("Turnstile is off: TURNSTILE_SECRET_KEY is empty, so /auth/email/login-code is not checked for a captcha")
            _off_logged = True
        return None
    token = (token or "").strip()
    if not token:
        return REQUIRED
    try:
        out = await _siteverify(settings.TURNSTILE_SECRET_KEY.strip(), token, remote_ip)
    except Exception:  # noqa: BLE001 - Cloudflare unreachable: let through, logged
        logger.exception("Turnstile siteverify did not answer; the request is let through")
        return None
    if out.get("success") is True:
        return None
    logger.info("Turnstile refused a token: %s", out.get("error-codes"))
    return FAILED
