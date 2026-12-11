"""The referral credit (batch 24, optional, off by default): a person's
balance with one club, spendable only on that club's tickets, before
payment, up to the ticket price. Never cash, never transferred.

Every change is an entry (wallet_entries) and the balance on the person's
`wallets` row, both in the caller's transaction, the row locked. A credit
taken back after it was spent can leave the balance below zero: the next
credit pays that off first (it is a sum). What is left 12 months after the
latest credit expires (the minute's sweep writes an `expired` entry).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.referrals.models import CREDIT, EXPIRED, RETURNED, SPENT, WalletEntries, Wallets

KEEP_FOR = timedelta(days=365)


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _row(session, user_id: int, club_id: int) -> Wallets:
    """The person's wallet with the club, made at 0 the first time, locked."""
    await session.execute(pg_insert(Wallets.__table__).values(user_id=user_id, club_id=club_id, balance_paise=0)
                          .on_conflict_do_nothing(index_elements=["user_id", "club_id"]))
    return await session.scalar(
        select(Wallets).where(Wallets.user_id == user_id, Wallets.club_id == club_id)
        .with_for_update().execution_options(populate_existing=True)
    )


async def add(session, user_id: int, club_id: int, kind: str, amount_paise: int, *, referral_id=None,
              registration_id=None, event_id=None, now: Optional[datetime] = None) -> WalletEntries:
    """One entry and the balance with it. Flushed, not committed."""
    now = now or _now()
    wallet = await _row(session, user_id, club_id)
    entry = WalletEntries(user_id=user_id, club_id=club_id, kind=kind, amount_paise=int(amount_paise), referral_id=referral_id,
                          registration_id=registration_id, event_id=event_id, created_at=now)
    if kind == CREDIT:
        wallet.expires_at = entry.expires_at = now + KEEP_FOR
    wallet.balance_paise = int(wallet.balance_paise or 0) + int(amount_paise)
    wallet.updated_at = now
    session.add(entry)
    await session.flush()
    return entry


def _usable(wallet: Optional[Wallets], now: datetime) -> int:
    if wallet is None or (wallet.expires_at is not None and wallet.expires_at <= now):
        return 0
    return max(0, int(wallet.balance_paise or 0))


async def available(session, user_id: Optional[int], club_id: int, now: Optional[datetime] = None) -> int:
    if not user_id:
        return 0
    wallet = await session.scalar(select(Wallets).where(Wallets.user_id == user_id, Wallets.club_id == club_id))
    return _usable(wallet, now or _now())


async def reserve(session, user_id: Optional[int], club_id: int, amount_paise: int) -> int:
    """What the wallet can pay of `amount_paise` now, the row locked until
    the caller's commit (spend then takes it)."""
    if not user_id or amount_paise <= 0:
        return 0
    exists = await session.scalar(select(Wallets.user_id).where(Wallets.user_id == user_id, Wallets.club_id == club_id))
    if exists is None:
        return 0
    return min(_usable(await _row(session, user_id, club_id), _now()), int(amount_paise))


async def spend(session, registration, club_id: int, amount_paise: int) -> None:
    if amount_paise > 0 and registration.user_id:
        await add(session, registration.user_id, club_id, SPENT, -int(amount_paise), registration_id=registration.id,
                  event_id=registration.event_id)


async def spent_on(session, registration_id) -> int:
    rows = (await session.execute(select(WalletEntries.kind, WalletEntries.amount_paise).where(
        WalletEntries.registration_id == registration_id, WalletEntries.kind.in_((SPENT, RETURNED))))).all()
    if any(k == RETURNED for k, _ in rows):
        return 0
    return -sum(a for k, a in rows if k == SPENT)


async def give_back(session, registration) -> int:
    """A ticket paid partly with credit, taken off the list: the credit goes
    back (once). Returns what went back."""
    back = await spent_on(session, registration.id)
    if back <= 0:
        return 0
    entry = await session.scalar(select(WalletEntries).where(WalletEntries.registration_id == registration.id,
                                                              WalletEntries.kind == SPENT).limit(1))
    await add(session, entry.user_id, entry.club_id, RETURNED, back, registration_id=registration.id, event_id=entry.event_id)
    return back


async def expire(session, now: Optional[datetime] = None, limit: int = 500) -> int:
    """What is left on wallets past their 12 months, written off. The caller commits."""
    now = now or _now()
    due = list((await session.execute(select(Wallets.user_id, Wallets.club_id).where(
        Wallets.balance_paise > 0, Wallets.expires_at <= now).limit(limit))).all())
    for user_id, club_id in due:
        wallet = await _row(session, user_id, club_id)
        if wallet.balance_paise > 0 and wallet.expires_at is not None and wallet.expires_at <= now:
            await add(session, user_id, club_id, EXPIRED, -int(wallet.balance_paise), now=now)
    return len(due)


async def page(session, user_id: int, *, before: Optional[str] = None, limit: int = 30) -> dict:
    """GET /me/wallet: the balance, by club, and the entries newest first
    (keyset `before`: the last entry's id on the page before). Three reads."""
    import uuid as _uuid

    from app.api.clubs.models import Clubs
    from app.api.events.models import Events

    now = _now()
    wallets = list((await session.scalars(select(Wallets).where(Wallets.user_id == user_id))).all())
    q = select(WalletEntries).where(WalletEntries.user_id == user_id)
    if before:
        try:
            anchor = await session.scalar(select(WalletEntries).where(
                WalletEntries.id == _uuid.UUID(str(before)), WalletEntries.user_id == user_id))
        except ValueError:
            anchor = None
        if anchor is not None:
            from sqlalchemy import or_, and_

            q = q.where(or_(WalletEntries.created_at < anchor.created_at,
                            and_(WalletEntries.created_at == anchor.created_at, WalletEntries.id < anchor.id)))
    rows = list((await session.scalars(q.order_by(WalletEntries.created_at.desc(), WalletEntries.id.desc()).limit(limit + 1))).all())
    more = len(rows) > limit
    rows = rows[:limit]
    club_ids = {w.club_id for w in wallets} | {r.club_id for r in rows}
    clubs = {c.id: c.name for c in (await session.scalars(select(Clubs).where(Clubs.id.in_(club_ids))
                                                         .execution_options(include_deleted=True))).all()} if club_ids else {}
    event_ids = {r.event_id for r in rows if r.event_id}
    events = {e.id: e for e in (await session.scalars(select(Events).where(Events.id.in_(event_ids))
                                                     .execution_options(include_deleted=True))).all()} if event_ids else {}
    by_club = [{"club": {"id": w.club_id, "name": clubs.get(w.club_id)}, "balance_paise": _usable(w, now),
                "owed_paise": max(0, -int(w.balance_paise or 0)),
                "expires_at": w.expires_at.isoformat() if w.expires_at else None}
               for w in sorted(wallets, key=lambda w: -int(w.balance_paise or 0))]
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    items = [{"id": str(r.id), "at": iso(r.created_at), "kind": r.kind, "amount_paise": int(r.amount_paise),
              "club": {"id": r.club_id, "name": clubs.get(r.club_id)},
              "event": ({"id": r.event_id, "name": events[r.event_id].name, "slug": events[r.event_id].slug}
                        if r.event_id in events else None)} for r in rows]
    return {"balance_paise": sum(b["balance_paise"] for b in by_club), "by_club": by_club, "items": items,
            "next_before": items[-1]["id"] if more and items else None}
