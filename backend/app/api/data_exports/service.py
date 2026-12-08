"""“Download my data” (batch 4): the DPDP export (admin_console.person_export)
for the person themselves, made in the background and fetched by a link.

1. `request_export`: a pending row (one at a time; at most DAILY a day), and
   the job that makes it. 409 EXPORT_IN_PROGRESS / 429 EXPORT_DAILY_LIMIT.
2. The job (`build`): person_export.write to a temp file, gzipped, put in the
   bucket under exports/ (a private folder: never on the media CDN), the row
   ready with its size and expiry (KEEP_DAYS), an email with the link, and a
   job at the expiry that deletes the file. Audited as `user.self_data_export`.
3. `download`: the person's own export only, while ready and unexpired: a
   presigned link to the file for LINK_SECONDS.
"""
from __future__ import annotations

import contextlib
import gzip
import logging
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.api.data_exports.models import EXPIRED, FAILED, PENDING, READY, DataExports
from app.core import jobs, public_urls
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

BUILD_JOB = "user.data_export.build"
EXPIRE_JOB = "user.data_export.expire"
KEEP_DAYS = 7
DAILY = 3
LINK_SECONDS = 600


def _now() -> datetime:
    return datetime.now(timezone.utc)


def view(row: DataExports) -> dict:
    return {
        "id": row.id, "status": row.status, "requested_at": row.requested_at, "ready_at": row.ready_at,
        "expires_at": row.expires_at, "rows": row.rows, "size_bytes": row.size_bytes,
    }


async def request_export(session, user) -> dict:
    since = _now() - timedelta(days=1)
    asked = int(await session.scalar(select(func.count()).select_from(DataExports).where(
        DataExports.user_id == user.id, DataExports.requested_at >= since)) or 0)
    if asked >= DAILY:
        raise CustomHTTPException(429, message=f"You can ask for your data {DAILY} times a day. Try again tomorrow.",
                                  error_code="EXPORT_DAILY_LIMIT")
    row = DataExports(user_id=user.id, status=PENDING, requested_at=_now())
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise CustomHTTPException(409, message="Your data is being put together already. We'll email you when it's ready.",
                                  error_code="EXPORT_IN_PROGRESS") from None
    await jobs.enqueue(session, BUILD_JOB, {"export_id": str(row.id)}, dedupe_key=f"data-export:{row.id}")
    out = view(row)
    await session.commit()
    return out


async def mine(session, user_id: int, limit: int = 10) -> list[dict]:
    rows = (await session.scalars(select(DataExports).where(DataExports.user_id == user_id)
                                  .order_by(DataExports.requested_at.desc()).limit(limit))).all()
    return [view(r) for r in rows]


def _gzip(src: str) -> str:
    fd, dst = tempfile.mkstemp(prefix="person-", suffix=".ndjson.gz")
    with open(src, "rb") as fin, os.fdopen(fd, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb") as fout:
        shutil.copyfileobj(fin, fout, 1024 * 1024)
    return dst


def _upload(path: str, key: str) -> None:
    from app.config import settings
    from app.core.storage import objects

    objects.client().upload_file(path, settings.S3_BUCKET, key, ExtraArgs={"ContentType": "application/gzip"})


def _delete(key: str) -> None:
    from app.config import settings
    from app.core.storage import objects

    objects.client().delete_object(Bucket=settings.S3_BUCKET, Key=key)


async def build(session, export_id) -> None:
    """Make one export (the job). Safe to run twice: only a pending row is built."""
    import asyncio

    from app.api.admin_console import person_export
    from app.api.audit import service as audit
    from app.api.users.models import Users

    row = await session.scalar(select(DataExports).where(DataExports.id == export_id).with_for_update(skip_locked=True))
    if row is None or row.status != PENDING:
        await session.commit()
        return
    user_id = row.user_id
    await session.commit()
    path = gz = None
    try:
        path, counts = await person_export.write(session, user_id)
        gz = await asyncio.to_thread(_gzip, path)
        key = f"exports/users/{user_id}/{export_id}.ndjson.gz"
        await asyncio.to_thread(_upload, gz, key)
        size = os.path.getsize(gz)
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        await session.execute(update(DataExports).where(DataExports.id == export_id, DataExports.status == PENDING)
                              .values(status=FAILED, error=type(exc).__name__[:200]))
        await session.commit()
        logger.warning("data export %s failed: %s", export_id, type(exc).__name__)
        raise
    finally:
        for p in (path, gz):
            if p:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(p)
    now = _now()
    expires = now + timedelta(days=KEEP_DAYS)
    await session.execute(update(DataExports).where(DataExports.id == export_id).values(
        status=READY, ready_at=now, expires_at=expires, storage_key=key, rows=sum(counts.values()), size_bytes=size))
    user = await session.get(Users, user_id)
    await audit.record(session, actor=user, action="user.self_data_export", entity_type="user", entity_id=user_id,
                       summary=f"User #{user_id} downloaded their own data (made)"[:255],
                       details={"export_id": str(export_id), "rows": sum(counts.values()), "tables": counts})
    await jobs.enqueue(session, EXPIRE_JOB, {"export_id": str(export_id)}, run_at=expires, dedupe_key=f"data-export-expire:{export_id}")
    await session.commit()
    if user is not None and user.email:
        _tell(user.email, user.full_name)


def _tell(email: str, name) -> None:
    from app.core.email import email as email_mod

    link = public_urls.site_url("/account/data")
    hello = f"Hi {name}," if name else "Hi,"
    text = (f"{hello}\n\nYour MyOtherApp data is ready. Download it here within {KEEP_DAYS} days (you'll need to sign in):\n"
            f"{link}\n\nIf you didn't ask for this, change your password and write to support.")
    html = (f"<p>{hello}</p><p>Your MyOtherApp data is ready. <a href=\"{link}\">Download it</a> within {KEEP_DAYS} days "
            f"(you'll need to sign in).</p><p>If you didn't ask for this, change your password and write to support.</p>")
    try:
        email_mod.send_email(recipients=[email], subject="Your MyOtherApp data is ready", text=text, html=html)
    except Exception:  # noqa: BLE001 - the export stands; the page shows it
        logger.warning("could not email a data export notice", exc_info=True)


async def expire(session, export_id) -> None:
    row = await session.scalar(select(DataExports).where(DataExports.id == export_id).with_for_update())
    if row is None or row.status != READY:
        await session.commit()
        return
    key = row.storage_key
    row.status, row.storage_key = EXPIRED, None
    await session.commit()
    if key:
        import asyncio

        with contextlib.suppress(Exception):
            await asyncio.to_thread(_delete, key)


async def download(session, user_id: int, export_id) -> str:
    """A short-lived link to the person's own ready export."""
    from app.core.storage import objects

    row = await session.scalar(select(DataExports).where(DataExports.id == export_id, DataExports.user_id == user_id))
    if row is None:
        raise CustomHTTPException(404, message="Export not found", error_code="EXPORT_NOT_FOUND")
    if row.status != READY or row.storage_key is None or (row.expires_at is not None and row.expires_at <= _now()):
        raise CustomHTTPException(409, message="This export is not ready, or it has expired. Ask for a new one.",
                                  error_code="EXPORT_NOT_READY", errors={"status": row.status})
    return objects.presigned_url(row.storage_key, expires=LINK_SECONDS)


@jobs.handler(BUILD_JOB, max_attempts=3, timeout=600.0, priority=jobs.LOW)
async def _build_job(p: dict) -> None:
    async with jobs.scope() as session:
        await build(session, p["export_id"])


@jobs.handler(EXPIRE_JOB, max_attempts=5, timeout=60.0, priority=jobs.LOW)
async def _expire_job(p: dict) -> None:
    async with jobs.scope() as session:
        await expire(session, p["export_id"])
