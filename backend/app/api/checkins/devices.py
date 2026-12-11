"""Which phones have the door console open (batch 13, club F2.x: "door mode
on 3 phones").

Every gate request (gate_auth.gate_actor) says the device is there: an
upsert of its gate_devices row, at most once every TOUCH_SECONDS per device
and process (a small in-memory note), after the response (a background
task) in a session of its own, so the request is never slowed or failed.

A device is "on" when it was seen in the last ACTIVE_SECONDS. The console
polls the gate while it is open, so a phone put away drops off within a
couple of minutes. Kiosks (tablets, app/api/kiosk) are counted apart, from
their own `last_seen_at`.
"""
from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.checkins.models import GateDevices
from app.api.deliveries.service import session_scope  # tests swap it for their own session

logger = logging.getLogger(__name__)

DEVICE_HEADER = "X-Gate-Device"
APP_HEADER = "X-App-Version"
TOUCH_SECONDS = 30
ACTIVE_SECONDS = 120
LIST_MAX = 200
_seen: dict[tuple[int, str], float] = {}
_SEEN_MAX = 20000


def _now() -> datetime:
    return datetime.now(timezone.utc)


def device_key(request, actor_key: str) -> str:
    raw = (request.headers.get(DEVICE_HEADER) or "").strip()
    if raw:
        return hashlib.sha256(f"d:{raw}".encode()).hexdigest()[:40]
    ua = request.headers.get("user-agent") or ""
    return hashlib.sha256(f"a:{actor_key}|{ua}".encode()).hexdigest()[:40]


def due(request, event_id: int, actor_key: str) -> Optional[dict]:
    """What touch() needs, when this device was not noted in the last
    TOUCH_SECONDS by this process; else None."""
    key = device_key(request, actor_key)
    memo = (int(event_id), key)
    mono = time.monotonic()
    if mono - _seen.get(memo, -1e9) < TOUCH_SECONDS:
        return None
    if len(_seen) > _SEEN_MAX:
        _seen.clear()
    _seen[memo] = mono
    return {"event_id": int(event_id), "key": key, "actor_key": actor_key, "kind": "app" if request.headers.get(APP_HEADER) else "web"}


async def touch(note: dict, name: Optional[str]) -> bool:
    """Note the device as seen now (`note` from due()); True when written."""
    event_id, key, actor_key, kind = note["event_id"], note["key"], note["actor_key"], note["kind"]
    try:
        now = _now()
        stmt = pg_insert(GateDevices.__table__).values(
            event_id=int(event_id), device_key=key, actor_key=actor_key[:80], name=(name or "")[:80] or None, kind=kind,
            first_seen_at=now, last_seen_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            constraint="uq_gate_devices_event_device",
            set_={"last_seen_at": stmt.excluded.last_seen_at, "name": stmt.excluded.name, "kind": stmt.excluded.kind,
                  "actor_key": stmt.excluded.actor_key},
            where=GateDevices.__table__.c.last_seen_at < now - timedelta(seconds=TOUCH_SECONDS),
        )
        async with session_scope() as s:
            await s.execute(stmt)
            await s.commit()
        return True
    except Exception:  # noqa: BLE001 - presence is a nicety; the scan goes on
        logger.warning("could not note the door device of event %s", event_id, exc_info=True)
        return False


def forget() -> None:
    _seen.clear()


#: Batch 25: the event summary's `door_phones` window.
RECENT_MINUTES = 10


async def counts(session, event_id: int, now: Optional[datetime] = None) -> dict:
    """{phones, kiosks, window_seconds, last_seen_at}: the door consoles and
    the kiosks seen in the last ACTIVE_SECONDS."""
    from app.api.kiosk.models import KioskDevices

    now = now or _now()
    since = now - timedelta(seconds=ACTIVE_SECONDS)
    phones, recent, last = (await session.execute(
        select(func.count().filter(GateDevices.last_seen_at >= since),
               func.count().filter(GateDevices.last_seen_at >= now - timedelta(minutes=RECENT_MINUTES)),
               func.max(GateDevices.last_seen_at))
        .where(GateDevices.event_id == event_id)
    )).one()
    kiosks = await session.scalar(select(func.count()).select_from(KioskDevices).where(
        KioskDevices.event_id == event_id, KioskDevices.revoked_at.is_(None), KioskDevices.role == "kiosk",
        KioskDevices.last_seen_at >= since,
    ))
    return {"phones": int(phones or 0), "kiosks": int(kiosks or 0), "window_seconds": ACTIVE_SECONDS,
            "last_seen_at": last.isoformat() if last else None,
            # Batch 25: the phones in door mode in the last RECENT_MINUTES.
            "phones_recent": int(recent or 0), "recent_minutes": RECENT_MINUTES}


async def listing(session, event_id: int, now: Optional[datetime] = None) -> list[dict]:
    """The event's door devices, the latest seen first (at most LIST_MAX)."""
    now = now or _now()
    since = now - timedelta(seconds=ACTIVE_SECONDS)
    rows = (await session.scalars(
        select(GateDevices).where(GateDevices.event_id == event_id)
        .order_by(GateDevices.last_seen_at.desc(), GateDevices.id.desc()).limit(LIST_MAX)
    )).all()
    return [{"id": r.id, "name": r.name, "kind": r.kind, "who": r.actor_key.split(":")[1] if ":" in r.actor_key else r.actor_key,
             "first_seen_at": r.first_seen_at.isoformat(), "last_seen_at": r.last_seen_at.isoformat(),
             "active": r.last_seen_at >= since} for r in rows]


