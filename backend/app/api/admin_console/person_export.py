"""One person's data, for a DPDP request (batch 3): every row the platform
holds about the account, as NDJSON.

What is "about the person": every table with a column that points at
users.id under one of PERSON_COLUMNS (their own rows: registrations,
check-ins via registrations, follows, comments, orders, cases, reports they
made, ...), plus the users row and their profile. Rows an admin wrote about
others (granted_by, resolved_by, ...) are not theirs and are left out.
Soft-deleted rows are included (they are still held). Columns that are
secrets (SECRET_RE: passwords, tokens, hashes, keys) are never written.

Each table is read off a server-side cursor (yield_per BATCH) under a
statement timeout and written to a temp file line by line; the file is
then streamed to the admin and removed. Nothing is held in memory but one
batch. The export is audited (`user.data_export`) before the file goes.

Line shapes: {"kind": "meta", ...} first, then {"table": name, "row": {...}}
per row, and {"table": name, "error": "timeout"} for a table that took too
long (the export still completes; the admin sees which part is missing).
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import tempfile
from datetime import datetime, timezone

import orjson
import sqlalchemy as sa

from app.response import CustomHTTPException

BATCH = 1000
TABLE_TIMEOUT_MS = 15000
PERSON_COLUMNS = ("user_id", "reporter_id", "follower_id", "author_id", "requester_user_id", "buyer_id", "blocker_id", "voter_id")
SECRET_RE = re.compile(r"(password|passwd|token|secret|hash|otp|totp|api_key|private_key|refresh)", re.I)


def _tables():
    """(table, column) for every table holding a person's own rows."""
    from app.db.base import AbstractSQLModel

    out = []
    for table in AbstractSQLModel.metadata.sorted_tables:
        for col in table.columns:
            if col.name in PERSON_COLUMNS and any(fk.column.table.name == "users" for fk in col.foreign_keys):
                out.append((table, col))
    return out


async def write(session, user_id: int) -> tuple[str, dict]:
    """The export on disk; returns (path, counts per table)."""
    from app.api.users.models import UserProfiles, Users

    users = Users.__table__
    if (await session.execute(sa.select(users.c.id).where(users.c.id == user_id))).first() is None:
        raise CustomHTTPException(404, message="There's no such person.", error_code="USER_NOT_FOUND")
    fd, path = tempfile.mkstemp(prefix="person-", suffix=".ndjson")
    f = os.fdopen(fd, "wb")
    counts: dict[str, int] = {}
    try:
        f.write(orjson.dumps({"kind": "meta", "user_id": user_id, "made_at": datetime.now(timezone.utc).isoformat(),
                              "note": "Every row the platform holds about this account. Secrets are left out."}) + b"\n")
        sources = [(users, users.c.id), (UserProfiles.__table__, UserProfiles.__table__.c.user_id)]
        sources += [(t, c) for t, c in _tables() if t.name not in ("users", UserProfiles.__tablename__)]
        # Check-ins are the registration's, not the user's: through it.
        from app.api.checkins.models import CheckIns

        regs = "SELECT id FROM event_registrations_link WHERE user_id = :uid"
        jobs = [(t.name, [c.name for c in t.columns if SECRET_RE.search(c.name)], f'"{c.name}" = :uid') for t, c in sources]
        jobs.append((CheckIns.__tablename__, [], f"registration_id IN ({regs})"))
        for name, secrets, where in jobs:
            n = 0
            # The row as Postgres writes it in JSON, less its secret columns:
            # no Python type processing, one statement per table.
            drop = " - ARRAY[" + ", ".join(f"'{x}'" for x in secrets) + "]::text[]" if secrets else ""
            stmt = sa.text(f'SELECT (to_jsonb(t){drop})::text FROM "{name}" t WHERE {where}').bindparams(uid=user_id)
            try:
                async with session.begin_nested():
                    await session.execute(sa.text(f"SET LOCAL statement_timeout = {TABLE_TIMEOUT_MS}"))
                    result = await session.stream(stmt.execution_options(yield_per=BATCH))
                    chunk: list[bytes] = []
                    async for (row,) in result:
                        chunk.append(b'{"table":' + orjson.dumps(name) + b',"row":' + row.encode() + b"}\n")
                        n += 1
                        if len(chunk) >= BATCH:
                            await asyncio.to_thread(f.writelines, chunk)
                            chunk = []
                    if chunk:
                        await asyncio.to_thread(f.writelines, chunk)
            except sa.exc.DBAPIError as e:
                if "statement timeout" not in str(e).lower() and "canceling statement" not in str(e).lower():
                    raise
                f.write(orjson.dumps({"table": name, "error": "timeout"}) + b"\n")
            if n:
                counts[name] = counts.get(name, 0) + n
        f.close()
    except BaseException:
        f.close()
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)
        raise
    return path, counts
