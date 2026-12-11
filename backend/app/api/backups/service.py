"""Database snapshots, taken on demand.

This is a convenience, not a backup regime. A snapshot someone remembers to
click is not a schedule, and one written to the same host as the database
survives neither a disk failure nor the instance going away. It exists because
the alternative today is nothing at all, and because an admin who can press a
button before a risky change will press it.

The dump is a full copy of the database -- every user's details, every payment
record, every password hash. Creating and downloading one are therefore the
most privileged actions the API offers, gated behind their own capability and
written to the audit log every time.
"""

import asyncio
import logging
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

from app.api.backups import offsite
from app.config import settings
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

# Custom format: compressed, and restorable selectively with pg_restore.
SUFFIX = ".dump"
# Anchored, and no path separators or dots beyond the suffix -- this value
# reaches the filesystem, so "../../etc/passwd" must not survive it.
SAFE_NAME = re.compile(r"^backup-\d{8}-\d{6}(-[a-z0-9]{1,16})?\.dump$")


@dataclass
class Backup:
    name: str
    size_bytes: int
    created_at: datetime
    pinned: bool = False
    #: Batch 22 (S7): the admin's words for it, and who took it (None: the nightly run).
    label: Optional[str] = None
    created_by: Optional[dict] = None


def backup_dir() -> Path:
    return Path(settings.BACKUP_DIR)


def _resolve(name: str) -> Path:
    """
    Turn a client-supplied name into a path inside the backup directory.

    Two checks, not one: the pattern rejects anything that is not a name this
    service generated, and the resolved path is then confirmed to be inside the
    directory. The second catches symlinks, which the first cannot see.
    """
    if not SAFE_NAME.match(name):
        raise CustomHTTPException(400, message="Not a valid backup name")

    directory = backup_dir().resolve()
    path = (directory / name).resolve()
    if not path.is_relative_to(directory):
        raise CustomHTTPException(400, message="Not a valid backup name")
    if not path.is_file():
        raise CustomHTTPException(404, message="That backup no longer exists")
    return path


def list_backups() -> list[Backup]:
    directory = backup_dir()
    if not directory.is_dir():
        return []
    rows = []
    for path in directory.glob(f"*{SUFFIX}"):
        if not path.is_file() or not SAFE_NAME.match(path.name):
            continue
        stat = path.stat()
        rows.append(
            Backup(
                name=path.name,
                size_bytes=stat.st_size,
                created_at=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
                pinned=_pin_path(path.name).exists(),
                **read_meta(path.name),
            )
        )
    # Newest first: the one you just took is the one you want.
    return sorted(rows, key=lambda b: b.created_at, reverse=True)


def _connection_params() -> dict[str, str]:
    """Pull host/port/user/password/dbname out of the configured URL."""
    url = urlparse(settings.DATABASE_URL_SYNC.replace("postgresql+psycopg2", "postgresql"))
    return {
        "host": url.hostname or "localhost",
        "port": str(url.port or 5432),
        "user": unquote(url.username or ""),
        "password": unquote(url.password or ""),
        "dbname": (url.path or "/").lstrip("/"),
    }


async def create_backup() -> Backup:
    if shutil.which("pg_dump") is None:
        raise CustomHTTPException(
            503,
            message=(
                "pg_dump is not installed in this container. Rebuild the backend "
                "image -- the Dockerfile installs postgresql-client, but a "
                "running container keeps the image it started from."
            ),
            error_code="PG_DUMP_MISSING",
        )

    directory = backup_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise CustomHTTPException(
            503, message=f"Backup directory is not writable: {error}"
        ) from error

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    name = f"backup-{stamp}{SUFFIX}"
    # Written under a temporary name and moved into place, so a crashed or
    # half-written dump never appears in the listing as if it were usable.
    final = directory / name
    partial = directory / f".{name}.partial"

    params = _connection_params()
    env = {**os.environ, "PGPASSWORD": params["password"]}

    process = await asyncio.create_subprocess_exec(
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-acl",
        f"--host={params['host']}",
        f"--port={params['port']}",
        f"--username={params['user']}",
        f"--file={partial}",
        params["dbname"],
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=600)
    except asyncio.TimeoutError:
        process.kill()
        partial.unlink(missing_ok=True)
        raise CustomHTTPException(504, message="The dump timed out after 10 minutes")

    if process.returncode != 0:
        partial.unlink(missing_ok=True)
        # Scrubbed: a connection error quotes the server it was talking to.
        detail = offsite.scrub((stderr or b"").decode(errors="replace").strip())
        # The version mismatch is the likely one and is unhelpful unless quoted:
        # pg_dump refuses to dump a server newer than itself.
        raise CustomHTTPException(
            500,
            message=f"pg_dump failed: {detail[:400] or 'no output'}",
            error_code="PG_DUMP_FAILED",
        )

    partial.replace(final)
    stat = final.stat()
    return Backup(
        name=final.name,
        size_bytes=stat.st_size,
        created_at=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
    )


def path_for_download(name: str) -> Path:
    return _resolve(name)


def delete_backup(name: str) -> None:
    path = _resolve(name)
    if _pin_path(name).exists():
        raise CustomHTTPException(
            409,
            message="That snapshot is pinned. Unpin it before deleting it.",
            error_code="BACKUP_PINNED",
        )
    path.unlink()
    _meta_path(name).unlink(missing_ok=True)


# --- Label and author (batch 22, S7) ------------------------------------------
# Kept the way the pin is: a hidden sidecar (".{name}.meta.json") beside the
# dump, so it needs no table and survives a restore of the database it copies.


def _meta_path(name: str) -> Path:
    return backup_dir() / f".{name}.meta.json"


def write_meta(name: str, *, label: Optional[str], created_by: Optional[dict]) -> None:
    import json

    data = {"label": label or None, "created_by": created_by or None}
    try:
        _meta_path(name).write_text(json.dumps(data))
    except OSError as error:  # never fails the snapshot itself
        logger.warning("backup meta for %s not written: %s", name, error)


def read_meta(name: str) -> dict:
    import json

    try:
        data = json.loads(_meta_path(name).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    label = data.get("label")
    by = data.get("created_by")
    return {"label": str(label)[:120] if label else None,
            "created_by": {"id": by.get("id"), "name": by.get("name")} if isinstance(by, dict) else None}


def keep_days() -> Optional[int]:
    """Batch 22 (S7): how many days a snapshot is kept (APP_BACKUP_KEEP_DAYS);
    None when snapshots are not pruned by age."""
    days = int(getattr(settings, "BACKUP_KEEP_DAYS", 0) or 0)
    return days if days > 0 else None


def expires_at(backup: "Backup") -> Optional[datetime]:
    """When the nightly prune will remove it: never while pinned or with no
    age limit."""
    from datetime import timedelta

    days = keep_days()
    if days is None or backup.pinned:
        return None
    return backup.created_at + timedelta(days=days)


# --- Pins -------------------------------------------------------------------
# A pinned snapshot is kept by the nightly prune and refused by DELETE. The pin
# is a hidden sidecar file beside the dump (".{name}.pin"), so it needs no
# table, survives a restore of the database it copies, and the listing glob
# ("*.dump") never sees it.


def _pin_path(name: str) -> Path:
    return backup_dir() / f".{name}.pin"


def set_pin(name: str, pinned: bool) -> Backup:
    path = _resolve(name)
    pin = _pin_path(name)
    if pinned:
        pin.touch(exist_ok=True)
    else:
        pin.unlink(missing_ok=True)
    stat = path.stat()
    return Backup(
        name=name,
        size_bytes=stat.st_size,
        created_at=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
        pinned=pinned,
        **read_meta(name),
    )


def is_pinned(name: str) -> bool:
    return _pin_path(name).exists()


# --- Nightly status ---------------------------------------------------------
# scripts/backup.py (the systemd timer, 03:00 IST) writes one small JSON file
# after every run, good or bad, so the dashboard can say "last night's backup:
# 412 MB, OK" or "late" without reading journald.

NIGHTLY_FILE = ".last-nightly.json"
#: A nightly run older than this is late (a day plus the timer's slack).
NIGHTLY_LATE_AFTER_HOURS = 26


def record_nightly(*, ok: bool, name: str | None = None, size_bytes: int | None = None,
                   error: str | None = None, offsite_key: str | None = None) -> None:
    import json

    directory = backup_dir()
    path = directory / NIGHTLY_FILE
    try:
        previous = json.loads(path.read_text()) if path.is_file() else {}
    except (OSError, ValueError):
        previous = {}
    now = datetime.now(timezone.utc).isoformat()
    row = {
        "last_run_at": now,
        "ok": ok,
        "name": name,
        "size_bytes": size_bytes,
        "error": (error or None) and offsite.scrub(error)[:400],
        "offsite_key": offsite_key,
        "last_ok_at": now if ok else previous.get("last_ok_at"),
        "last_ok_size_bytes": size_bytes if ok else previous.get("last_ok_size_bytes"),
    }
    try:
        directory.mkdir(parents=True, exist_ok=True)
        partial = directory / f".{NIGHTLY_FILE}.partial"
        partial.write_text(json.dumps(row))
        partial.replace(path)
    except OSError as err:
        logger.warning("could not record the nightly backup status: %s", err)


def nightly_status(now: datetime | None = None) -> dict:
    """The last scheduled run: when, OK or not, size; `state` is ok, failed,
    late (no good run within NIGHTLY_LATE_AFTER_HOURS) or never."""
    import json

    now = now or datetime.now(timezone.utc)
    path = backup_dir() / NIGHTLY_FILE
    try:
        row = json.loads(path.read_text()) if path.is_file() else None
    except (OSError, ValueError):
        row = None
    if not row:
        return {"state": "never", "last_run_at": None, "last_ok_at": None, "ok": None,
                "name": None, "size_bytes": None, "last_ok_size_bytes": None, "error": None}
    last_ok = row.get("last_ok_at")
    if not row.get("ok"):
        state = "failed"
    elif not last_ok or (now - datetime.fromisoformat(last_ok)).total_seconds() > NIGHTLY_LATE_AFTER_HOURS * 3600:
        state = "late"
    else:
        state = "ok"
    return {
        "state": state,
        "last_run_at": row.get("last_run_at"),
        "last_ok_at": last_ok,
        "ok": row.get("ok"),
        "name": row.get("name"),
        "size_bytes": row.get("size_bytes"),
        "last_ok_size_bytes": row.get("last_ok_size_bytes"),
        "error": row.get("error"),
    }


#: Seconds an off-site upload may take before the caller stops waiting.
UPLOAD_TIMEOUT = 900


@dataclass
class OffsiteResult:
    tier: str
    key: Optional[str] = None
    sha256: Optional[str] = None
    error: Optional[str] = None


async def copy_offsite(backup: Backup, *, scheduled: bool = False, s3=None) -> Optional[OffsiteResult]:
    """Upload `backup` to the off-site bucket (app/api/backups/offsite.py).
    None when off-site copies are off. A failure is returned, not raised: the
    local dump is still good, and the caller says what happened."""
    if not offsite.enabled():
        return None
    directory = backup_dir()
    tier = offsite.tier_for(backup.created_at, directory, scheduled=scheduled)
    try:
        copy = await asyncio.wait_for(
            asyncio.to_thread(offsite.upload, directory / backup.name, tier=tier, s3=s3),
            timeout=UPLOAD_TIMEOUT,
        )
    except Exception as error:  # noqa: BLE001 -- reported to the caller
        message = offsite.scrub(f"{type(error).__name__}: {error}")[:300]
        logger.error("Off-site copy of %s failed: %s", backup.name, message)
        return OffsiteResult(tier=tier, error=message)
    return OffsiteResult(tier=tier, key=copy.key, sha256=copy.sha256)
