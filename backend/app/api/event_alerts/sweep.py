"""Event alerts' sweep (batch 5): every ten minutes, on one process, the due
alerts are handed to the digest job and unconfirmed ones past a week are
deleted (service.hand_out). The mails themselves are jobs."""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from app.api.event_alerts import service
from app.db import lock_keys
from app.db.locks import singleton

logger = logging.getLogger(__name__)

SWEEP_LOCK = lock_keys.EVENT_ALERTS_SWEEP
FIRST_LOOK_SECONDS = 120
EVERY_SECONDS = 600


async def run(session) -> Optional[dict]:
    async with singleton(session, SWEEP_LOCK) as mine:
        if not mine:
            return None
        done = await service.hand_out(session)
    if done["handed_out"] or done["expired_unconfirmed"]:
        logger.info("event alerts: %d handed out, %d unconfirmed deleted", done["handed_out"], done["expired_unconfirmed"])
    return done


async def sweep_loop() -> None:
    from app.core import jobs

    await asyncio.sleep(FIRST_LOOK_SECONDS)
    while True:
        try:
            async with jobs.scope() as session:
                await run(session)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the next pass tries again
            logger.exception("event alerts sweep failed")
        await asyncio.sleep(EVERY_SECONDS)
