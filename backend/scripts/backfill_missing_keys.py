"""Every registration's stored missing answers (missing_keys), worked out once
after the deploy of migration scale_missing_keys (app/api/missing_answers
service.backfill_missing). The guest list's Missing filter reads the stored
column and works out only rows it doesn't cover yet; this fills it, so that
read is an index read. A batch of 1000 rows at a time (--batch), each batch
locked with SKIP LOCKED and committed before the next. Safe to run again,
and worth re-running after big form edits or on a schedule: only rows not
covered (new, answer changed, form changed) are touched.

    $DC exec -T backend python -m scripts.backfill_missing_keys                 # dry run: how many events and rows
    $DC exec -T backend python -m scripts.backfill_missing_keys --apply         # does it
    $DC exec -T backend python -m scripts.backfill_missing_keys --apply --event 123

Prints one JSON line: {"dry_run", "events", "rows"}.
"""
import argparse
import asyncio
import json
import sys

sys.path.insert(0, ".")

from app.db import registry  # noqa: E402,F401  (every model, for the relationships)
from app.api.missing_answers import service  # noqa: E402
from app.db.core import AsyncSessionLocal  # noqa: E402


async def run(*, apply: bool, event_id, batch: int) -> dict:
    async with AsyncSessionLocal() as session:
        return await service.backfill_missing(session, event_id=event_id, apply=apply, batch=batch)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the stored answers (default: a dry run)")
    parser.add_argument("--event", type=int, default=None, help="only this event")
    parser.add_argument("--batch", type=int, default=1000, help="rows per batch, each committed (default 1000)")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(apply=args.apply, event_id=args.event, batch=args.batch)), default=str))


if __name__ == "__main__":
    main()
