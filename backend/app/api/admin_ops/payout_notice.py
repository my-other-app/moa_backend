"""The email a club gets when an admin records a payout to it (batch 18,
owner decision 10 Dec).

Sent when a payout becomes "sent" by an admin's hand:
- POST /admin/payouts/clubs/{club_id} (a payout recorded by hand), and
- POST /admin/payouts/{payout_id}/sent (a run's due payout marked paid).

A job after the commit (`enqueue`, one per payout), so the admin's answer
never waits on the mail provider. It says the amount, the reference and the
date it was paid, the events it covers and what was taken off them:
Razorpay's fee, MyOtherApp's commission, and refunds (chargebacks with them).

**The events covered.**
- A run's payout: its own lines (club_balance.service.payout_lines), the
  same as the club's Payouts page shows.
- A payout recorded by hand pays toward the club's balance, not toward
  particular sales: the events whose money was not yet in a payout when it
  was recorded (the open ledger lines), each with its sales and deductions.
  The next run nets the hand payout off them.
Nothing is listed when the ledger has no lines for the club (not backfilled):
the email then says the amount, reference and date only.

**To whom.** The club's owner account's address, the club's contact address,
and its team members with the admin role (who see the money). One email
each, deduplicated, with an idempotency key per payout and address.

**`notify`.** Set to "email" (with `notified_at`) once at least one email
went; it stays null when there was nobody to write to. Voiding a payout, or
marking it failed or returned, sends nothing (nothing did before).
"""
from __future__ import annotations

import asyncio
import html as html_mod
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select, update

from app.api.admin_ops.models import ClubPayouts
from app.core import jobs

logger = logging.getLogger(__name__)

JOB = "admin_ops.payout_notice"
EMAIL = "email"
#: Events listed in the email; the rest are summed into one line.
MAX_EVENTS = 25


async def enqueue(session, payout_id: int) -> None:
    """The notice, after the caller's commit: one per payout, ever (dedupe)."""
    await jobs.enqueue(session, JOB, {"payout_id": int(payout_id)}, dedupe_key=f"payout_notice:{int(payout_id)}")


async def recipients(session, club) -> list[str]:
    """The owner account's address, the club's contact address, the admins on its team."""
    from app.api.club_access.models import ClubMembers
    from app.api.users.models import Users
    from app.core.mail.suppression import normal

    found: list[Optional[str]] = []
    if club.user_id:
        found.append(await session.scalar(select(Users.email).where(Users.id == club.user_id).execution_options(include_deleted=True)))
    found.append(club.contact_email)
    found += list((await session.scalars(
        select(ClubMembers.email).where(ClubMembers.club_id == club.id, ClubMembers.role == "admin", ClubMembers.status == "active")
    )).all())
    out: list[str] = []
    for a in found:
        a = normal(a)
        if a and "@" in a and a not in out:
            out.append(a)
    return out


def _blank_line(event_id, name) -> dict:
    return {"event": {"id": event_id, "name": name}, "sales_paise": 0, "fees_paise": 0, "commission_paise": 0, "refunds_paise": 0}


async def _open_lines(session, club_id: int) -> list[dict]:
    """A hand payout's events: the club's ledger lines not yet in a payout, per event."""
    from app.api.club_balance.models import CHARGEBACK, COMMISSION, FEE, REFUND, SALE, ClubBalanceEntries as E, ClubBalanceOpen as O
    from app.api.events.models import Events

    rows = (await session.execute(
        select(E.event_id, E.kind, func.sum(E.amount_paise))
        .join(O, O.entry_id == E.id)
        .where(O.club_id == club_id, E.event_id.isnot(None), E.kind.in_((SALE, FEE, COMMISSION, REFUND, CHARGEBACK)))
        .group_by(E.event_id, E.kind)
    )).all()
    ids = {r[0] for r in rows}
    names = dict((await session.execute(
        select(Events.id, Events.name).where(Events.id.in_(ids)).execution_options(include_deleted=True))).all()) if ids else {}
    lines: dict = {}
    for event_id, kind, amount in rows:
        line = lines.setdefault(event_id, _blank_line(event_id, names.get(event_id)))
        key = {SALE: "sales_paise", FEE: "fees_paise", COMMISSION: "commission_paise", REFUND: "refunds_paise", CHARGEBACK: "refunds_paise"}[kind]
        line[key] += int(amount or 0)
    return list(lines.values())


async def figures(session, p: ClubPayouts) -> dict:
    """{events: [{event, sales_paise, fees_paise, commission_paise, refunds_paise, net_paise}], totals, carried_paise}.
    Deductions are negative, as on the ledger."""
    from app.api.club_balance import service as balance

    carried = 0
    if p.origin == "run":
        got = await balance.payout_lines(session, p.id)
        events = [
            {**_blank_line(e["event"]["id"], e["event"]["name"]), "sales_paise": e["sales_paise"], "fees_paise": e["fees_paise"],
             "commission_paise": e["commission_paise"], "refunds_paise": e["refunds_paise"] + e["chargebacks_paise"]}
            for e in got["events"]
        ]
        cf = got["carried_forward"]
        carried = int(cf.get("total_paise") or 0) - int(cf.get("refunds_after_payout_paise") or 0)
    else:
        events = await _open_lines(session, p.club_id)
    for e in events:
        e["net_paise"] = e["sales_paise"] + e["fees_paise"] + e["commission_paise"] + e["refunds_paise"]
    events.sort(key=lambda e: -e["sales_paise"])
    totals = {k: sum(e[k] for e in events) for k in ("sales_paise", "fees_paise", "commission_paise", "refunds_paise", "net_paise")}
    return {"events": events, "totals": totals, "carried_paise": carried}


def _inr(paise: int) -> str:
    """₹1,23,456.78 -- Indian grouping."""
    neg = paise < 0
    rupees, p = divmod(abs(int(paise)), 100)
    s = str(rupees)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return f"{'−' if neg else ''}₹{s}.{p:02d}"


def _date(d) -> str:
    return f"{d.day} {d.strftime('%b %Y')}" if d else ""


def compose(club_name: str, p: ClubPayouts, f: dict) -> dict:
    """{subject, text, html} of the notice."""
    from app.api.club_balance.service import paise
    from app.config import settings
    from app.core.email import plain

    amount = _inr(paise(p.amount))
    subject = f"{amount} paid to {club_name} · ref {p.reference}"
    intro = [
        f"Hi {club_name},",
        f"MyOtherApp has paid {amount} to your bank account for your ticket and store sales.",
        f"Reference: {p.reference}\nPaid on: {_date(p.paid_on)}",
    ]
    rows = f["events"]
    shown, rest = rows[:MAX_EVENTS], rows[MAX_EVENTS:]

    def line(e: dict) -> str:
        parts = [f"sales {_inr(e['sales_paise'])}", f"Razorpay fee {_inr(e['fees_paise'])}"]
        if e["commission_paise"]:
            parts.append(f"commission {_inr(e['commission_paise'])}")
        if e["refunds_paise"]:
            parts.append(f"refunds {_inr(e['refunds_paise'])}")
        parts.append(f"net {_inr(e['net_paise'])}")
        return f"{e['event']['name'] or 'An event'}: " + ", ".join(parts)

    breakdown: list[str] = []
    if shown:
        breakdown.append("Events covered" if p.origin == "run" else "Events with sales not yet paid out when this payout was recorded")
        breakdown += [line(e) for e in shown]
        if rest:
            breakdown.append(f"…and {len(rest)} more event(s): net {_inr(sum(e['net_paise'] for e in rest))}")
        t = f["totals"]
        taken = [f"Razorpay fees {_inr(t['fees_paise'])}"]
        if t["commission_paise"]:
            taken.append(f"MyOtherApp commission {_inr(t['commission_paise'])}")
        if t["refunds_paise"]:
            taken.append(f"refunds {_inr(t['refunds_paise'])}")
        breakdown.append(f"In all: sales {_inr(t['sales_paise'])}; taken off: " + ", ".join(taken) + f"; net {_inr(t['net_paise'])}.")
        if f.get("carried_paise"):
            breakdown.append(f"Adjustments from earlier payouts (payouts by hand, returned payouts, fee corrections): {_inr(f['carried_paise'])}.")
    if p.note:
        breakdown.append(f"Note from MyOtherApp: {p.note}")
    outro = ["You'll find every payout, line by line, in your dashboard under Finance → Payouts. Questions? Reply to this email."]
    paragraphs = intro + breakdown + outro
    button = ("See your payouts", settings.PUBLIC_WEB_URL.rstrip("/") + "/finance")
    return {"subject": subject[:200], "text": plain.text(paragraphs, button=button), "html": plain.render(paragraphs, button=button)}


@jobs.handler(JOB, max_attempts=4, timeout=120.0)
async def _job(p: dict) -> None:
    await send(int(p["payout_id"]))


async def send(payout_id: int, session=None) -> bool:
    """Send the notice of one payout, if it is still a sent payout and was not
    told yet. True when at least one email went."""
    from app.api.clubs.models import Clubs
    from app.core.email import email as email_mod

    async with (jobs.scope() if session is None else _same(session)) as s:
        row = await s.get(ClubPayouts, payout_id, populate_existing=True)
        if row is None or row.voided_at is not None or row.status != "sent" or row.notified_at is not None:
            await s.commit()
            return False
        club = await s.scalar(select(Clubs).where(Clubs.id == row.club_id).execution_options(include_deleted=True))
        to = await recipients(s, club) if club is not None else []
        mail = compose(club.name, row, await figures(s, row)) if to else None
        await s.commit()
        sent = 0
        for address in to:
            try:
                await asyncio.to_thread(
                    email_mod.send_email, recipients=[address], subject=mail["subject"], text=mail["text"], html=mail["html"],
                    idempotency_key=f"payout-notice:{payout_id}:{address}",
                )
                sent += 1
            except Exception:  # noqa: BLE001 -- one address failing is not the others'
                logger.warning("payout %s: the notice to one address could not be sent", payout_id, exc_info=True)
        if to and not sent:
            raise RuntimeError(f"payout {payout_id}: no notice could be sent")
        if sent:
            await s.execute(update(ClubPayouts).where(ClubPayouts.id == payout_id)
                            .values(notify=EMAIL, notified_at=datetime.now(timezone.utc)).execution_options(synchronize_session=False))
            await s.commit()
        return bool(sent)


class _same:
    """A caller's own session, as `jobs.scope()` would give one (tests)."""

    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False
